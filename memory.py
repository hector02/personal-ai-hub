"""Local, persistent hybrid retrieval for small household collections."""
import preferences
import array
import base64
import io
import math
import re
import sqlite3
import threading
from contextlib import closing
from engines import ENGINES

def model():
    return preferences.current()['embedding']
LOCK = threading.Lock()
SCHEMA = """
CREATE TABLE IF NOT EXISTS passages(
 id INTEGER PRIMARY KEY AUTOINCREMENT, record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
 page INTEGER, pos INTEGER NOT NULL, text TEXT NOT NULL, version TEXT, vector BLOB);
CREATE INDEX IF NOT EXISTS by_record ON passages(record_id);
CREATE TABLE IF NOT EXISTS citations(
 msg INTEGER REFERENCES chat(id) ON DELETE CASCADE,
 passage INTEGER REFERENCES passages(id) ON DELETE CASCADE,
 number INTEGER, PRIMARY KEY(msg,number));
"""
STOP = set("the a an is are my i what when where how to of for in on do me and can you tell did does this it that was".split())

def split(db, rid, body, pdf=False):
    pages = body.split('\f') if pdf else [body]
    for page, text in enumerate(pages,1):
        for start in range(0,len(text),640):
            part = text[start:start+760]
            if part.strip():
                db.execute('INSERT INTO passages(record_id,page,pos,text) VALUES(?,?,?,?)',
                           (rid,page if pdf else None,start,part))
            if start+760>=len(text):
                break

def migrate(db):
    db.executescript(SCHEMA)
    with db:
        db.execute('BEGIN IMMEDIATE')
        for r in db.execute('SELECT * FROM records WHERE NOT EXISTS (SELECT 1 FROM passages WHERE record_id=records.id)'):
            split(db,r['id'],r['body'],r['kind']=='pdf')

def extract(encoded):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ValueError("PDF support needs pypdf. Run python -m pip install pypdf and retry.")
    try:
        raw = base64.b64decode(encoded,validate=True)
        if not raw.startswith(b'%PDF-') or len(raw)>8*1024*1024:
            raise ValueError
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted or len(reader.pages)>200:
            raise ValueError
        pages=[]
        size=0
        for page in reader.pages:
            text=(page.extract_text() or '').replace('\f',' ').strip()
            size+=len(text)+1
            if size>500001:
                raise ValueError
            pages.append(text)
    except Exception as exc:
        raise ValueError('Cannot import this PDF. Use a valid unlocked PDF under 8 MiB, 200 pages and 500,000 characters.') from exc
    if not any(pages):
        raise ValueError('No readable text. Scanned documents need OCR first.')
    return '\f'.join(pages)

def version():
    try:
        for m in ENGINES['Ollama'].fetch('/api/tags')['models']:
            if 'cloud' not in str(m.get('name')).lower() and m.get('name') in (model(),model()+':latest') and not (m.get('remote_host') or m.get('remote_model')):
                return model()+':'+m['digest'] if m.get('digest') else None
    except (OSError,KeyError,TypeError,ValueError):
        pass
    return None

def embed(texts):
    data=ENGINES['Ollama'].fetch('/api/embed',dict(model=model(),input=texts,truncate=True))
    vectors=data['embeddings']
    if len(vectors)!=len(texts):
        raise ValueError('Incorrect vector count')
    for v in vectors:
        norm=math.hypot(*v)
        if not norm or not math.isfinite(norm):
            raise ValueError('Invalid vector')
        yield array.array('f',(x/norm for x in v))

def status(db,ver):
    total,ready=db.execute('SELECT COUNT(*),COUNT(CASE WHEN version=? AND vector IS NOT NULL THEN 1 END) FROM passages',(ver,)).fetchone()
    return dict(total=total,ready=ready,available=bool(ver),model=model())

@preferences.consistent
def index(connect, reset=False):
    ver=version()
    if not ver:
        raise ValueError('Check Ollama and the configured local embedding model.')
    if not LOCK.acquire(False):
        raise ValueError('Indexing is already in progress.')
    try:
        with closing(connect()) as db:
            if reset:
                with db: db.execute('UPDATE passages SET version=NULL,vector=NULL')
            rows=db.execute("""SELECT p.id,r.title,p.text FROM passages p JOIN records r ON r.id=p.record_id
                WHERE p.version IS NOT ? OR p.vector IS NULL ORDER BY p.id LIMIT 16""",(ver,)).fetchall()
            if rows:
                vectors=list(embed(['title: '+r['title']+' | text: '+r['text'] for r in rows]))
                with db:
                    db.executemany('UPDATE passages SET vector=?,version=? WHERE id=?',
                                   [(v.tobytes(),ver,r['id']) for v,r in zip(vectors,rows)])
            return status(db,ver)
    finally:
        LOCK.release()

def words(s):
    return set(re.findall(r'\w+',s.casefold()))-STOP

def source(row,number):
    return dict(id=row['record_id'],title=row['title'],page=row['page'],offset=row['pos'],
                excerpt=row['text'],passage=row['id'],number=number)

def search(connect,q,docs=False):
    q=q.strip()[:2000]
    if not q:
        raise ValueError('Enter a question.')
    terms=words(q)
    with closing(connect()) as db:
        ver=version()
        state=status(db,ver)
        vector=None
        if state['ready']:
            try:
                vector=next(embed(['task: search result | query: '+q]))
            except (OSError,ValueError,KeyError,TypeError):
                pass
        ranked=[]
        for r in db.execute('SELECT p.*,r.title,r.kind FROM passages p JOIN records r ON r.id=p.record_id'):
            if docs and r['kind']=='memory':
                continue
            overlap=len(terms & words(r['title']+' '+r['text']))/max(1,len(terms))
            sim=0
            if vector is not None and r['version']==ver and r['vector']:
                v=array.array('f',r['vector'])
                if len(v)==len(vector):
                    sim=sum(x*y for x,y in zip(v,vector))
            if overlap or sim>=0.32:
                ranked.append((0.55*overlap+max(0,sim),r['id'],r))
        ranked.sort(reverse=True)
        method='Hybrid' if vector is not None else 'Keyword'
        return dict(sources=[source(r,i) for i,(_,_,r) in enumerate(ranked[:4],1)],method=method,index=state)

def citations(db,msg):
    return [source(r,r['number']) for r in db.execute("""SELECT p.*,r.title,c.number FROM citations c
        JOIN passages p ON p.id=c.passage JOIN records r ON r.id=p.record_id
        WHERE c.msg=? ORDER BY c.number""",(msg,))]
