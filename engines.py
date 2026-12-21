"""Local inference adapters. No credentials, redirects, proxies or remote endpoints."""
import preferences
import ctypes
import json
import os
import time
import urllib.request
from pathlib import Path

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def sample():
    try:
        return _sample()
    except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError, AttributeError):
        return None  # restricted /proc or unavailable OS counters

def _sample():
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        ticks = [ctypes.c_ulonglong() for _ in range(3)]
        if not kernel.GetSystemTimes(*(ctypes.byref(v) for v in ticks)):
            return None
        idle, kernel_time, user = [v.value for v in ticks]
        class Memory(ctypes.Structure):
            _fields_ = [('size',ctypes.c_uint32), ('load',ctypes.c_uint32),
                        ('values',ctypes.c_ulonglong * 7)]
        mem = Memory()
        mem.size = ctypes.sizeof(mem)
        if kernel.GlobalMemoryStatusEx(ctypes.byref(mem)):
            return idle, kernel_time + user, mem.load
    elif Path('/proc/stat').exists():
        nums = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
        mem = {k:int(v.split()[0]) for k,v in (line.split(':') for line in Path('/proc/meminfo').read_text().splitlines())}
        return sum(nums[3:5]), sum(nums), round(100*(1-mem['MemAvailable']/mem['MemTotal']))

class Engine:
    def request(self, route, body=None):
        req = urllib.request.Request((getattr(self, 'probe_url', None) or self.url)+route, data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Content-Type':'application/json'})
        return client.open(req,timeout=300 if body is not None else 3)

    def fetch(self, route, body=None):
        with self.request(route,body) as resp:
            return json.loads(resp.read() or b'{}')

    def validate(self, name):
        if name not in self.models():
            raise ValueError("Model unavailable. Refresh the model list.")

    def run(self, name, messages, limit):
        before = sample()
        start = time.perf_counter()
        first = None
        rate = None
        finished = False
        answer = []
        with self.stream(name,messages,limit) as response:
            for line in response:
                line = line.strip()
                if not line or line.startswith(b':'):
                    continue
                if line.startswith(b'data:'):
                    line = line[5:].strip()
                if line == b'[DONE]':
                    finished = True
                    break
                item = json.loads(line)
                if item.get('error'):
                    raise ValueError("Inference failed. Check the local engine console.")
                choice = (item.get('choices') or [{}])[0]
                delta = item.get('message') or choice.get('delta') or {}
                part = delta.get('content') or ''
                if part:
                    if first is None:
                        first = time.perf_counter()-start
                    answer.append(part)
                if item.get('eval_duration'):
                    rate = item.get('eval_count',0)*1e9/item['eval_duration']
                elif item.get('timings',{}).get('predicted_per_second'):
                    rate = item['timings']['predicted_per_second']
                finished |= bool(item.get('done') or choice.get('finish_reason'))
        elapsed = time.perf_counter()-start
        after = sample()
        if not finished or not ''.join(answer).strip():
            raise ValueError("Incomplete or empty response. Check model settings and token limit.")
        cpu = None
        if before and after and after[1]>before[1]:
            cpu = round(100*(1-(after[0]-before[0])/(after[1]-before[1])),1)
        return dict(answer=''.join(answer).strip(),seconds=round(elapsed,3),
                    first_ms=round(first*1000),tps=round(rate,2) if rate else None,
                    cpu=cpu,ram=after[2] if after else None)

class Ollama(Engine):
    @property
    def url(self):
        return preferences.current()['ollama']
    def models(self):
        return [m['name'] for m in self.fetch('/api/tags')['models']
                if 'cloud' not in m['name'].lower() and not m.get('remote_host') and not m.get('remote_model')]
    def manage(self,name,action):
        self.fetch('/api/generate',dict(model=name,stream=False,keep_alive='10m' if action=='load' else 0))
    def stream(self,name,messages,limit):
        return self.request('/api/chat',dict(model=name,stream=True,messages=messages,
                            options=dict(num_ctx=preferences.current()["context"],num_predict=limit,temperature=preferences.current()["temperature"])))

class LlamaCpp(Engine):
    @property
    def url(self):
        return preferences.current()['llama']
    def models(self):
        return [m['id'] for m in self.fetch('/v1/models')['data']
                if (m.get('status') or {}).get('value') not in ('downloading','incomplete')]
    def manage(self,name,action):
        try:
            self.fetch('/models/'+action,dict(model=name))
        except urllib.error.HTTPError as err:
            raise ValueError("Model control requires llama.cpp router mode. Check the server console.") from err
    def stream(self,name,messages,limit):
        return self.request('/v1/chat/completions',dict(model=name,messages=messages,stream=True,
                            temperature=preferences.current()["temperature"],max_tokens=limit,timings_per_token=True))

ENGINES = {'Ollama':Ollama(), 'llama.cpp':LlamaCpp()}
