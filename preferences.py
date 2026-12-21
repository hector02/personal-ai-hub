"""Loopback-only engine settings. Pin each request to a consistent configuration."""
import json
import os
import re
import tempfile
import threading
from contextvars import ContextVar
from functools import wraps

DEFAULT = dict(ollama='http://127.0.0.1:11434', llama='http://127.0.0.1:8080',
               provider='Ollama', chat='', embedding='embeddinggemma',
               temperature=0.2, context=4096, tokens=600)
_active = DEFAULT.copy()
_snapshot = ContextVar('hub_settings', default=None)
_write = threading.Lock()


def current():
    return _snapshot.get() or _active


def consistent(fn):
    @wraps(fn)
    def pinned(*args, **kwargs):
        token = _snapshot.set(current())
        try:
            return fn(*args, **kwargs)
        finally:
            _snapshot.reset(token)
    return pinned


def validate(raw):
    if not isinstance(raw, dict) or raw.keys() != DEFAULT.keys():
        raise ValueError('Expected a complete engine configuration.')
    cfg = raw.copy()
    for key in ('ollama', 'llama'):
        match = re.fullmatch(r'http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})/?', str(cfg[key]))
        if not match or not 1 <= int(match[1]) <= 65535:
            raise ValueError('Use http://127.0.0.1:port for each local engine.')
        cfg[key] = 'http://127.0.0.1:' + str(int(match[1]))
    if cfg['provider'] not in ('Ollama', 'llama.cpp'):
        raise ValueError('Unknown engine.')
    for key in ('chat', 'embedding'):
        name = cfg[key]
        if not isinstance(name, str) or len(name)>256 or not name.isprintable() or 'cloud' in name.lower():
            raise ValueError('Choose a local model.')
        cfg[key] = name.strip()
    if not re.fullmatch(r'[a-zA-Z0-9_.:/-]+', cfg['embedding']):
        raise ValueError('Enter a local Ollama embedding model name.')
    for key, low, high in [('context',512,131072), ('tokens',1,8192), ('temperature',0,2)]:
        types = (int,float) if key=='temperature' else (int,)
        if type(cfg[key]) not in types or not low <= cfg[key] <= high:
            raise ValueError(f'{key} must be between {low} and {high}.')
    if cfg['tokens'] >= cfg['context']:
        raise ValueError('Maximum output must be smaller than the context window.')
    return cfg


def load(path):
    global _active
    _active = validate(json.loads(path.read_text(encoding='utf-8'))) if path.exists() else DEFAULT.copy()


def save(path, raw):
    global _active
    cfg = validate(raw)
    with _write:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(json.dumps(cfg, indent=2).encode())
        try:
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
        _active = cfg
    return cfg
