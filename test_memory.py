import tempfile
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
import hub
import memory

class Retrieval(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for k,v in [('DATA',Path(tmp.name)),('DB',Path(tmp.name)/'test.db')]:
            f=patch.object(hub,k,v)
            f.start()
            self.addCleanup(f.stop)
        with hub.session() as db:
            db.execute("INSERT INTO records(title,body,kind) VALUES('Vehicle','secret insurance renewal','memory')")
            db.commit()
            memory.migrate(db)
            memory.migrate(db)
            body='Cover page\fThe vehicle policy expires in March.'
            rid=db.execute("INSERT INTO records(title,body,kind) VALUES('demo.pdf',?,'pdf')",(body,)).lastrowid
            memory.split(db,rid,body,True)

    def test_close_after_commit(self):
        with hub.session() as db:
            db.execute("INSERT INTO chat(role,content) VALUES('user','saved')")
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
        self.assertEqual(hub.history()[0]['content'], 'saved')

    def test_close_after_rollback(self):
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with hub.session() as db:
                db.execute("INSERT INTO chat(role,content) VALUES('user','discard')")
                raise RuntimeError("abort")
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
        self.assertEqual(hub.history(), [])

    def test_hybrid(self):
        def fake(route,body=None):
            if route=='/api/tags':
                return {'models':[dict(name='embeddinggemma:latest',digest='demo')]}
            return {'embeddings':[[1,0] if any(w in x for w in ('expires','renewal','automobile')) else [0,1] for x in body['input']]}
        with patch.object(memory.ENGINES['Ollama'],'fetch',side_effect=fake):
            self.assertEqual(memory.index(hub.connect)['ready'],3)
            r=memory.search(hub.connect,'automobile',True)
            self.assertEqual(r['method'],'Hybrid')
            self.assertEqual([s['page'] for s in r['sources']],[2])
            self.assertEqual(memory.index(hub.connect,True)['ready'],3)

    @patch('memory.version',return_value=None)
    def test_keyword_and_chat(self,_):
        engine=Mock()
        engine.run.return_value=dict(answer='March [1]')
        with hub.session() as db:
            db.execute("INSERT INTO chat(role,content) VALUES('user','secret')")
        r=hub.ask('vehicle','model',engine,True)
        self.assertEqual(r['method'],'Keyword')
        self.assertNotIn('secret',str(engine.run.call_args))
        self.assertIn('page 2',str(engine.run.call_args))
        self.assertEqual(hub.history()[-1]['sources'][0]['page'],2)
        self.assertTrue(hub.ask('volcano','model',engine,True)['skipped'])
        engine.run.assert_called_once()
        with hub.session() as db:
            db.execute("DELETE FROM records WHERE kind='pdf'")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM citations").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM passages").fetchone()[0],1)

    def test_invalid_pdf(self):
        with self.assertRaises(ValueError):
            memory.extract('AA==')

if __name__=='__main__':
    unittest.main()
