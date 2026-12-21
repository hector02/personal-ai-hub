"""Read-only folder sync. One background writer, persisted source registry."""
import base64
import hashlib
import io
import os
from pathlib import Path
import stat
import threading
import time
from zipfile import ZipFile
import memory

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots(id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE,
 paused INTEGER DEFAULT 0, checked TEXT, note TEXT DEFAULT 'Waiting');
CREATE TABLE IF NOT EXISTS files(root INTEGER REFERENCES roots(id) ON DELETE CASCADE,
 name TEXT, digest TEXT, rid INTEGER REFERENCES records(id) ON DELETE CASCADE,
 PRIMARY KEY(root,name));
CREATE INDEX IF NOT EXISTS file_records ON files(rid);
"""
TYPES = {'.pdf','.txt','.md','.log','.csv','.json','.docx','.xlsx'}
LIMIT = 8*1024*1024

def linked(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400

def safe(path):
    return all(not linked(p.lstat()) for p in [*reversed(path.parents), path])

def extract(raw,ext):
    if ext=='.pdf':
        return memory.extract(base64.b64encode(raw))
    if ext in ('.docx','.xlsx'):
        with ZipFile(io.BytesIO(raw)) as z:
            if sum(x.file_size for x in z.infolist())>32*1024*1024:
                raise ValueError('Office file too large')
        if ext=='.docx':
            from docx import Document
            doc=Document(io.BytesIO(raw))
            lines=[p.text for p in doc.paragraphs]
            lines.extend(' | '.join(c.text for c in row.cells) for t in doc.tables for row in t.rows)
        else:
            from openpyxl import load_workbook
            book=load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
            lines=[]
            size=0
            try:
                for sheet in book:
                    if (sheet.max_row or 0)>50000 or (sheet.max_column or 0)>512:
                        raise ValueError('Sheet too large')
                    lines.append(sheet.title)
                    for row in sheet.values:
                        line=' | '.join(str(x) if x is not None else '' for x in row)
                        size+=len(line)
                        if size>500000: raise ValueError('Too much text')
                        if line.strip(' |'): lines.append(line)
            finally:
                book.close()
        return '\n'.join(lines).strip()
    return raw.decode('utf-8-sig').strip()

def windows_events(path,stop,wake,live):
    import ctypes as c
    from ctypes import wintypes as w
    k=c.WinDLL('kernel32',use_last_error=True)
    start=k.FindFirstChangeNotificationW
    start.argtypes=[w.LPCWSTR,w.BOOL,w.DWORD]
    start.restype=w.HANDLE
    wait=k.WaitForSingleObject
    wait.argtypes=[w.HANDLE,w.DWORD]
    wait.restype=w.DWORD
    again=k.FindNextChangeNotification
    close=k.FindCloseChangeNotification
    again.argtypes=close.argtypes=[w.HANDLE]
    h=start(str(path),True,0x1|0x2|0x8|0x10)
    if h in (None,c.c_void_p(-1).value): return
    try:
        live.set()
        wake.set()
        while not stop.is_set():
            code=wait(h,500)
            if code==258: continue
            if code!=0 or not again(h): break
            wake.set()
    finally:
        live.clear()
        close(h)

class Sync:
    def __init__(self,session,connect,data,period=300):
        self.session,self.connect,self.data=session,connect,data.resolve()
        self.period=period
        self.end=threading.Event()
        self.wake=threading.Event()
        self.listeners={}
        self.phase='Idle'
        self.worker=threading.Thread(target=self.loop,daemon=True)
        with session() as db: db.executescript(SCHEMA)

    def status(self):
        with self.session() as db:
            rows=[dict(r) for r in db.execute("""SELECT roots.*,count(name) AS files,
                count(distinct rid) AS docs FROM roots LEFT JOIN files ON root=roots.id GROUP BY roots.id""")]
            for r in rows:
                item=self.listeners.get(r['id'])
                r['live']=bool(item and item[1].is_set())
            counts=db.execute('SELECT count(*),count(vector) FROM passages').fetchone()
        return dict(roots=rows,phase=self.phase,total=counts[0],stored=counts[1])

    def change(self,action,data):
        with self.session() as db:
            db.execute('BEGIN IMMEDIATE')
            if action=='add':
                raw=data.get('path','').strip().strip('"')
                path=Path(raw)
                if not path.is_absolute() or str(path).startswith(('\\\\','//')) or '..' in path.parts:
                    raise ValueError('Enter an absolute local folder path.')
                if not path.is_dir() or not safe(path) or path==Path(path.anchor) or path==Path.home():
                    raise ValueError('Choose a specific local directory without links or junctions.')
                for other in [self.data,*[Path(r[0]) for r in db.execute('SELECT path FROM roots')]]:
                    if path.is_relative_to(other) or other.is_relative_to(path):
                        raise ValueError('Folder overlaps another source or Hub data.')
                db.execute('INSERT INTO roots(path) VALUES(?)',(str(path),))
            elif action=='remove':
                key=int(data['id'])
                db.execute('DELETE FROM records WHERE id IN (SELECT rid FROM files WHERE root=?)',(key,))
                db.execute('DELETE FROM roots WHERE id=?',(key,))
            elif action in ('pause','resume'):
                db.execute('UPDATE roots SET paused=? WHERE id=?',(int(action=='pause'),int(data['id'])))
            elif action!='scan':
                raise ValueError('Unknown action')
        self.wake.set()

    def active(self,key):
        with self.session() as db:
            return db.execute('SELECT 1 FROM roots WHERE id=? AND paused=0',(key,)).fetchone()

    def scan(self,key,path):
        if not path.is_dir() or not safe(path):
            raise OSError('unavailable')
        with self.session() as db:
            known={r['digest']:r['rid'] for r in db.execute('SELECT * FROM files WHERE root=?',(key,))}
        groups={}
        failed=[]
        def fail(exc): raise exc
        for folder,dirs,files in os.walk(path,onerror=fail):
            parent=Path(folder)
            if not safe(parent): raise OSError('link')
            dirs[:]=sorted(n for n in dirs if not n.startswith('.') and not linked((parent/n).lstat()))
            for i,n in enumerate(sorted(files)):
                p=parent/n
                ext=p.suffix.lower()
                if n.startswith(('.','~$')) or ext not in TYPES: continue
                if self.end.is_set() or (i%32==0 and not self.active(key)): return
                name=str(p.relative_to(path))
                self.phase='Checking '+name
                info=p.lstat()
                if linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink>1: continue
                try:
                    with p.open('rb') as f: raw=f.read(LIMIT+1)
                    if len(raw)>LIMIT: raise ValueError('File too large')
                    after=p.lstat()
                    if (info.st_mtime_ns,info.st_size)!=(after.st_mtime_ns,after.st_size):
                        raise OSError('file changing')
                    digest=hashlib.sha256(ext.encode()+b'\0'+raw).hexdigest()
                    if digest not in groups:
                        body=None
                        if digest not in known:
                            body=extract(raw,ext)
                            if not body or len(body)>500000: raise ValueError('Text length')
                        groups[digest]=([],body,ext)
                    groups[digest][0].append(name)
                except (OSError,PermissionError):
                    raise
                except Exception as exc:
                    failed.append(name+' ('+type(exc).__name__+')')
        if self.end.is_set() or not path.is_dir() or not safe(path): return
        with self.session() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM roots WHERE id=? AND paused=0',(key,)).fetchone(): return
            old={r['name']:r['digest'] for r in db.execute('SELECT * FROM files WHERE root=?',(key,))}
            current={n:d for d,(names,_,_) in groups.items() for n in names}
            if old!=current:
                db.execute('DELETE FROM files WHERE root=?',(key,))
                for digest,rid in known.items():
                    if digest not in groups: db.execute('DELETE FROM records WHERE id=?',(rid,))
                for digest,(names,body,ext) in groups.items():
                    title=path.name+'/'+names[0]
                    if digest in known:
                        rid=known[digest]
                        db.execute('UPDATE records SET title=? WHERE id=?',(title,rid))
                    else:
                        rid=db.execute('INSERT INTO records(title,body,kind) VALUES(?,?,?)',
                            (title,body,'pdf' if ext=='.pdf' else 'document')).lastrowid
                        memory.split(db,rid,body,ext=='.pdf')
                    db.executemany('INSERT INTO files VALUES(?,?,?,?)',[(key,n,digest,rid) for n in names])
            note='Synced' if not failed else f'{len(failed)} skipped: '+', '.join(failed[:3])
            db.execute("UPDATE roots SET checked=datetime('now','localtime'),note=? WHERE id=?",(note,key))

    def cycle(self):
        with self.session() as db:
            sources={r['id']:Path(r['path']) for r in db.execute('SELECT * FROM roots WHERE paused=0')}
        for key,(stop,live,thread) in list(self.listeners.items()):
            if key not in sources or not thread.is_alive() or not sources[key].is_dir():
                stop.set()
                del self.listeners[key]
        for key,path in sources.items():
            if self.end.is_set():return
            try:
                if os.name=='nt' and key not in self.listeners and path.is_dir() and safe(path):
                    stop,live=threading.Event(),threading.Event()
                    t=threading.Thread(target=windows_events,args=(path,stop,self.wake,live),daemon=True)
                    self.listeners[key]=(stop,live,t)
                    t.start()
                self.scan(key,path)
            except OSError:
                with self.session() as db:
                    db.execute("UPDATE roots SET note='Unavailable or file busy. Previous index retained.' WHERE id=?",(key,))
        self.phase='Idle'
        if sources and memory.version():
            while not self.end.is_set() and not self.wake.is_set():
                self.phase='Embedding passages'
                result=memory.index(self.connect)
                if result['ready']>=result['total']:break
        self.phase='Idle'

    def loop(self):
        while not self.end.is_set():
            self.wake.clear()
            try:self.cycle()
            except Exception as exc:
                self.phase='Retry pending · '+type(exc).__name__
            if self.wake.wait(self.period): self.end.wait(0.7)

    def close(self):
        self.end.set()
        self.wake.set()
        if self.worker.is_alive():self.worker.join(2)
        for stop,_,thread in list(self.listeners.values()):
            stop.set()
            thread.join(1)
