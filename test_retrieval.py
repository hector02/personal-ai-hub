"""Exercise the actual prompt and SQLite store with synthetic data, offline."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import hub
import memory
import retrieval


TCP = 'Explain the difference between TCP and UDP in three sentences.'
BUDGET = 'What is the approved budget for Falcon900?'


class RetrievalPrivacy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for change in (patch.object(hub, 'DATA', root), patch.object(hub, 'DB', root/'test.db'),
                       patch.object(memory, 'version', return_value=None)):
            change.start()
            self.addCleanup(change.stop)
        with hub.session() as db:
            memory.migrate(db)
        self.add('Refrigerator','The difference between the three warranty plans is private. FRIDGE_SECRET','memory')
        self.add('project.txt','Project Falcon900 launches on 10 October 2028.')
        self.add('manager.txt','The project manager of Falcon900 is Rahul Mehta.')
        self.add('budget.txt','The approved budget for Falcon900 is 85 lakh rupees.')
        self.add('other.txt','The approved budget for Falcon901 is 70 lakh rupees.')
        self.engine = Mock()
        self.engine.run.return_value = {'answer':'Test answer'}

    def add(self, title, body, kind='document'):
        with hub.session() as db:
            rid = db.execute('INSERT INTO records(title,body,kind) VALUES(?,?,?)',
                             (title,body,kind)).lastrowid
            memory.split(db,rid,body)

    def ask(self, question, mode='auto'):
        return hub.ask(question,'stub',self.engine,mode=mode)

    def titles(self, question):
        return {s['title'] for s in self.ask(question)['sources']}

    def test_tcp_udp_no_access(self):
        self.ask('Tell me about Falcon900')
        with patch.object(memory,'search',side_effect=AssertionError('retrieval attempted')):
            reply = self.ask(TCP)
        self.assertEqual(reply['scope'],'general')
        self.assertEqual(reply['sources'],[])
        messages = self.engine.run.call_args.args[1]
        self.assertEqual(len(messages),2)
        self.assertNotIn('FRIDGE_SECRET',str(messages))
        self.assertNotIn('Falcon900',str(messages))

    def test_general_overrides_personal(self):
        self.assertEqual(hub.ask(BUDGET, 'stub', self.engine, docs=True, mode='general')['sources'], [])
        with patch.object(memory,'search',side_effect=AssertionError('retrieval attempted')):
            self.assertEqual(self.ask('What is my Falcon900 budget?', 'general')['sources'],[])

    def test_explicit_notes(self):
        self.add('network.txt','TCP uses connections. UDP sends datagrams.')
        self.assertEqual(self.titles('Explain TCP and UDP using my notes'),{'network.txt'})

    def test_no_weak_hits(self):
        self.assertEqual(memory.search(hub.connect,TCP)['sources'],[])
        self.assertEqual(memory.search(hub.connect,'warranty printer error')['sources'],[])
        self.assertEqual(memory.search(hub.connect,'the and is')['sources'],[])

    def test_semantic_only_search_excluded_from_prompt(self):
        self.assertIsNone(retrieval.score({'printer'},set(),{'fridge'},0.99,True))
        self.assertIsNone(retrieval.score({'printer'},set(),{'fridge'},0.77,False))
        self.assertIsNotNone(retrieval.score({'automobile'},set(),{'car'},0.9,False))

    def test_memory_and_docs(self):
        q='What is my refrigerator warranty?'
        self.assertEqual(self.titles(q),{'Refrigerator'})
        self.assertTrue(self.ask(q,'documents')['skipped'])

    def test_falcon_targeted_and_combined(self):
        self.assertEqual(self.titles(BUDGET),{'budget.txt'})
        self.assertEqual(self.titles('What is the launch date and approved budget for Falcon900?'),
                         {'budget.txt','project.txt'})
        self.assertEqual(self.titles('Who is the project manager of Falcon900?'),{'manager.txt'})

    def test_budget_change_and_deletion(self):
        self.assertIn('85 lakh',self.ask(BUDGET)['answer'])
        self.engine.run.assert_not_called()
        with hub.session() as db:
            db.execute("DELETE FROM records WHERE title='budget.txt'")
        self.add('budget.txt','The approved budget for Falcon900 is 95 lakh rupees.')
        updated = self.ask(BUDGET)
        self.assertIn('95 lakh',updated['answer'])
        self.assertNotIn('85 lakh',str(updated))
        self.engine.run.assert_not_called()
        with hub.session() as db:
            db.execute("DELETE FROM records WHERE title='budget.txt'")
        self.engine.run.reset_mock()
        for mode in ('auto','documents','personal'):
            self.assertTrue(self.ask(BUDGET,mode)['skipped'])
        self.engine.run.assert_not_called()
        self.assertEqual(self.titles('Tell me everything you know about Falcon900.'),
                         {'project.txt','manager.txt'})
        self.assertNotIn('lakh',str(self.engine.run.call_args))

    def test_quote_verification_and_history(self):
        self.add('allocation.txt','The allocation for Plan300 is 85 lakh rupees.')
        for answer, expected in [('No reference','retrieved'),('85 lakh [1]','unverified'),
                ('"The allocation for Plan300 is 85 lakh." [1]','unverified'),
                ('"The allocation for Plan300 is 85 lakh rupees." [1]','quote')]:
            self.engine.run.return_value={'answer':answer}
            self.assertEqual(self.ask('What is the allocation for Plan300?')['sources'][0]['evidence'],expected)
            self.assertEqual(hub.history()[-1]['sources'][0]['evidence'],expected)

    def test_invalid_mode_fails_closed(self):
        with self.assertRaises(ValueError):
            self.ask(TCP,'unknown')
        self.engine.run.assert_not_called()
