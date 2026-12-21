"""Local routing and evidence checks. Never send a classification prompt."""
import re

# These words describe the request rather than the subject.
FILLER = set("""
a an the and or are is were was of in on for to my our your me i you he she it
its this that about from with by as into has have had be do does did how why
who when where which what can could would will should please explain tell
show find give list know compare difference between vs versus three sentence
sentences words brief briefly simple terms everything details information summary overview summarize using use based according
saved stored document documents records notes files file personal imported
""".split())
PERSONAL = re.compile(r'\b(my|our|mine|saved|uploaded|imported|attached)\b|'
                      r'\b(?:from|using|in|search|check) (?:the )?(?:documents?|records?|files?|notes)\b', re.I)
EXPLAIN = re.compile(r'^(?:please\s+)?(?:explain|compare|define|describe|teach|how (?:does|do)|'
                     r'what (?:is|are) (?:the )?(?:difference|meaning))\b|\b(?:vs|versus)\b', re.I)
MIN_COVERAGE = 0.50
SEMANTIC_SEARCH = 0.78


def terms(text):
    aliases = {'launches':'launch','launched':'launch','launching':'launch',
               'approved':'approve','allocated':'allocate','expires':'expire','expiry':'expire'}
    return {aliases.get(s,s) for s in re.findall(r'[^\W_]+', text.casefold())
            if s not in FILLER and (len(s)>1 or s.isdigit())}


def identifiers(tokens):
    return {s for s in tokens if any(c.isalpha() for c in s) and any(c.isdigit() for c in s)}


def route(question, mode):
    if mode not in ('auto', 'general', 'personal', 'documents'):
        raise ValueError('Unknown answer mode.')
    if mode != 'auto':
        return mode
    if PERSONAL.search(question):
        return 'personal'
    if EXPLAIN.search(question.strip()):
        return 'general'
    if identifiers(terms(question)):
        return 'personal'
    return 'general'


def score(query, anchors, passage, similarity, for_prompt):
    if not query or (anchors and not anchors.intersection(passage)):
        return None
    hits = query & passage
    coverage = len(hits) / len(query)
    # Avoid sending other fields about the same entity for a targeted request.
    topic = query - anchors - {'project', 'approve', 'allocate', 'date', 'amount'}
    if anchors and topic and not topic.intersection(passage):
        return None
    if not anchors and (coverage < MIN_COVERAGE or (len(query)>1 and len(hits)<2)):
        # Allow synonym-only discovery for explicit search, never prompt injection.
        if for_prompt or similarity < SEMANTIC_SEARCH:
            return None
    return 0.75 * coverage + 0.25 * max(similarity, 0)


def evidence(answer, sources):
    """Verify quoted text only. A source number alone proves no claim."""
    mentioned = set(re.findall(r'\[(\d+)\]', answer))
    for s in sources:
        number = str(s['number'])
        s['evidence'] = 'retrieved'
        if number not in mentioned:
            continue
        s['evidence'] = 'unverified'
        excerpt = ' '.join(s['excerpt'].split())
        # A full, standalone quoted line must match a complete source sentence.
        sentences = re.split(r'(?<=[.!?])\s+', excerpt)
        for line in answer.splitlines():
            match = re.fullmatch(r'["“]([^"“”]{12,760})["”]\s*\['+number+r'\]', line.strip())
            if match and ' '.join(match[1].split()) in sentences:
                s['evidence'] = 'quote'
                break
    return sources
