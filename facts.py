"""Conservative source extraction. No model, embeddings or document instructions."""
import re
from datetime import datetime
from decimal import Decimal

import retrieval

FIELDS = ('Budget', 'Launch date', 'Project manager')
MONEY = (r'(?P<value>(?:₹\s*|INR\s+|Rs\.?\s*)?'
         r'(?:\d{1,3}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
         r'(?:\s*(?:lakhs?|crores?|million))?(?:\s*(?:rupees?|INR))?)')
DATE = r'(?P<value>\d{1,2}\s+[a-z]{3,9}\s+\d{4}|\d{4}-\d{2}-\d{2})'
PERSON = r"(?P<value>[^\W\d_][^\W\d_'-]*(?:[-' ][^\W\d_]+){0,5})"


def request(question):
    terms = retrieval.terms(question)
    ids = retrieval.identifiers(terms)
    if len(ids) != 1:
        return None
    fields = [name for key, name in zip(('budget','launch','manager'),FIELDS) if key in terms]
    if not fields:
        return None
    code = ids.pop()
    return code, fields


def patterns(code):
    subject = r'(?:project\s+)?' + re.escape(code)
    link = r'(?:\s+is\s+|\s*[:=]\s*)'
    label = r'(?:(?:approved|allocated)\s+)?budget'
    return {
        'Budget': (rf'(?:(?:the )?{label} (?:of|for) {subject}|'
                   rf"{subject}(?:'s)? {label})"+link+MONEY),
        'Launch date': (rf'(?:{subject} (?:launches|launched|will launch) on |'
                        rf'(?:(?:the )?launch date (?:of|for) {subject}|'
                        rf"{subject}(?:'s)? launch date)"+link+')'+DATE),
        'Project manager': (rf'(?:(?:the )?(?:project )?manager (?:of|for) {subject}|'
                            rf"{subject}(?:'s)? (?:project )?manager)"+link+PERSON)
    }


def canonical(field, raw):
    if field == 'Budget':
        amount = Decimal(re.search(r'[0-9]+(?:\.[0-9]+)?',raw.replace(',',''))[0])
        scale = next((v for k,v in [('lakh',100000),('crore',10000000),('million',1000000)]
                      if k in raw.lower()),1)
        return amount * scale
    if field == 'Launch date':
        for fmt in ('%d %B %Y','%d %b %Y','%Y-%m-%d'):
            try:
                return datetime.strptime(raw,fmt).date()
            except ValueError:
                continue
        return None
    if set(raw.lower().split()) & {'none','not','unknown','pending','unassigned','undecided','tbd','vacant'}:
        return None
    return raw.casefold()


def check(db, query, docs):
    code, fields = query
    compiled = {k:re.compile(v,re.I) for k,v in patterns(code).items() if k in fields}
    groups = {k:{} for k in fields}
    examined = 0
    # Check every candidate, including results outside the top four vector hits.
    rows = db.execute("""SELECT p.*,r.title FROM passages p JOIN records r ON r.id=p.record_id
                         WHERE (?=0 OR r.kind!='memory') AND instr(lower(p.text),?)>0
                         ORDER BY p.id""",(int(docs),code))
    for row in rows:
        examined += 1
        for line in row['text'].splitlines():
            for sentence in re.split(r'(?<=[!?])\s+|(?<!Rs\.)(?<!rs\.)(?<=\.)\s+',line):
                sentence = ' '.join(sentence.split())
                for field, pattern in compiled.items():
                    match = pattern.fullmatch(sentence.rstrip('.!?'))
                    if not match:
                        continue
                    raw = match['value']
                    key = canonical(field,raw)
                    if key is not None:
                        groups[field].setdefault(key,(row,sentence))
    sources, lines, states = {}, [], []
    for field, values in groups.items():
        if not values:
            lines.append(field + ' — no matching statement found.')
            states.append('Missing evidence')
            continue
        conflict = len(values)>1
        states.append('Conflict' if conflict else 'Source text')
        lines.append(field + (f' — {len(values)} different values. Check the sources.' if conflict else ''))
        for row, sentence in list(values.values())[:6]:
            if row['id'] not in sources:
                sources[row['id']] = dict(id=row['record_id'],title=row['title'],page=row['page'],
                    offset=row['pos'],excerpt=row['text'],passage=row['id'],number=len(sources)+1)
            lines.append(f'"{sentence}" [{sources[row["id"]]["number"]}]')
        if len(values)>6:
            lines.append('Showing six distinct values.')
    state = ('Conflict' if 'Conflict' in states else 'Partial evidence' if len(set(states))>1 else states[0])
    return dict(answer='\n'.join(lines),sources=list(sources.values()),method='Local fact check',
                index=None,skipped=True,review=state,detail=f'{examined} passages containing the ID checked. '
                'Only recognized statements are shown. No chat model used.')


def guard(answer, refs):
    """Reject absent reference IDs and numeric values missing from cited passages."""
    by_number = {str(s['number']):s['excerpt'] for s in refs}
    for line in answer.splitlines():
        cited = re.findall(r'\[(\d+)\]', line)
        if any(n not in by_number for n in cited):
            return 'The answer referred to a source outside these results.'
        text = re.sub(r'\[\d+\]', '', line)
        evidence = ' '.join(by_number[n] for n in (cited or by_number))
        def numbers(value):
            return {n.replace(',','') for n in re.findall(r'(?<!\w)\d+(?:[.,]\d+)*(?!\w)', value)}
        def scaled(value):
            return {(n.replace(',',''),unit.casefold().rstrip('s')) for n,unit in
                    re.findall(r'(?<!\w)(\d+(?:[.,]\d+)*)\s*(lakh[s]?|crore[s]?|millions?|billions?)\b', value, re.I)}
        if scaled(text) - scaled(evidence):
            return 'An amount and its unit did not match the referenced evidence.'
        if numbers(text) - numbers(evidence):
            return 'A number in the answer was missing from the referenced evidence.'
    return None
