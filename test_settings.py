"""Configuration and loopback HTTP integration without installed AI engines."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import hub
import engines
import memory
import preferences as prefs


class Models(hub.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        data = {'/api/tags': {'models': [{'name':'demo'}, {'name':'tiny-embed:latest','digest':'abc'},
                                         {'name':'example-cloud'}]},
                '/v1/models': {'data':[{'id':'local-gguf'}]}}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(data[self.path]).encode())


class Settings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'engines.json'
        for change in (patch.object(prefs,'_active',prefs.DEFAULT.copy()),
                       patch.object(hub,'DATA',self.path.parent),
                       patch.object(hub,'DB',self.path.parent/'test.db')):
            change.start()
            self.addCleanup(change.stop)
        with hub.session() as db:
            memory.migrate(db)
            db.executescript(hub.folders.SCHEMA)

    def server(self, handler):
        server = hub.ThreadingHTTPServer(('127.0.0.1',0),handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return 'http://127.0.0.1:'+str(server.server_port)

    def request(self, url, data=None, token=hub.TOKEN):
        req = urllib.request.Request(url, None if data is None else json.dumps(data).encode(),
                                     {'Content-Type':'application/json','X-Hub-Token':token})
        with engines.client.open(req,timeout=5) as r:
            return json.load(r)

    def test_restrict_addresses(self):
        for url in ['http://10.0.0.1:8080','http://localhost:80/path','http://127.0.0.1:0',
                    'http://localhost:123@external','http://localhost:65536','file:///etc']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                prefs.validate(dict(prefs.DEFAULT,ollama=url))

    def test_invalid_settings_preserve_file(self):
        prefs.save(self.path,prefs.DEFAULT)
        for change in [dict(temperature=float('nan')),dict(context=True),dict(tokens=5000),
                       dict(embedding='demo-cloud'),dict(provider='unavailable')]:
            with self.assertRaises(ValueError):
                prefs.save(self.path,dict(prefs.DEFAULT,**change))
        self.assertEqual(json.loads(self.path.read_text()),prefs.DEFAULT)

    def test_reload(self):
        prefs.save(self.path,dict(prefs.DEFAULT,ollama='http://localhost:3000/',chat='demo'))
        prefs.load(self.path.with_name('missing.json'))
        self.assertEqual(prefs.current(),prefs.DEFAULT)
        prefs.load(self.path)
        self.assertEqual(engines.ENGINES['Ollama'].url,'http://127.0.0.1:3000')
        self.assertEqual(prefs.current()['chat'],'demo')

    def test_consistent_during_request(self):
        @prefs.consistent
        def existing():
            prefs.save(self.path,dict(prefs.DEFAULT,embedding='new'))
            return memory.model()
        self.assertEqual(existing(),'embeddinggemma')
        self.assertEqual(memory.model(),'new')

    def test_request_options(self):
        prefs.save(self.path,dict(prefs.DEFAULT,temperature=0.7,context=8192))
        for engine in engines.ENGINES.values():
            with patch.object(engine,'request') as request:
                engine.stream('demo',[],100)
                data=request.call_args.args[1]
                self.assertEqual(data.get('options',data)['temperature'],0.7)
                if 'options' in data:
                    self.assertEqual(data['options']['num_ctx'],8192)

    def test_check_save_discover(self):
        api = self.server(hub.Handler)+'/api/'
        url = self.server(Models)
        cfg = dict(prefs.DEFAULT,ollama=url,llama=url,embedding='tiny-embed',chat='demo')
        probe = self.request(api+'check',cfg)
        self.assertEqual(probe['Ollama']['models'],['demo','tiny-embed:latest'])
        self.assertEqual(probe['llama.cpp']['models'],['local-gguf'])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.request(api+'settings',cfg),cfg)
        status = self.request(api+'status')
        self.assertEqual(status['engines']['Ollama'],['demo'])
        self.assertEqual(status['settings'],cfg)
        self.assertEqual(memory.version(),'tiny-embed:abc')


    def test_invalid_token_rejected_before_json(self):
        api = self.server(hub.Handler)+'/api/'
        for action in ('check', 'settings'):
            req = urllib.request.Request(api+action, b'{' + b'x' * 16384,
                {'Content-Type':'application/json', 'X-Hub-Token':'wrong'})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                engines.client.open(req, timeout=5)
            with caught.exception as response:
                self.assertEqual(response.code, 403)
                self.assertEqual(json.load(response), {'error':'Unauthorized'})
        self.assertFalse(self.path.exists())

    def test_token_required(self):
        api = self.server(hub.Handler)+'/api/'
        for action in ['check','settings']:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.request(api+action,prefs.DEFAULT,token='invalid')
            self.assertEqual(error.exception.code,403)
            error.exception.close()
        self.assertFalse(self.path.exists())
