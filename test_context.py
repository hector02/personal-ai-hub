"""Prompt regressions using real SQLite retrieval and a local model stub."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import hub
import memory


class PromptContext(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for change in (patch.object(hub, 'DATA', root),
                       patch.object(hub, 'DB', root / 'test.db'),
                       patch.object(memory, 'version', return_value=None)):
            change.start()
            self.addCleanup(change.stop)
        with hub.session() as db:
            memory.migrate(db)
        self.add('project.txt', 'BlueFalcon742 launches in December 2028.')
        self.add('budget.txt', 'BlueFalcon742 budget is 75 lakh.')
        self.engine = Mock()
        self.engine.run.return_value = {'answer': '75 lakh [1]'}
        first = hub.ask('BlueFalcon742 overview', 'stub', self.engine)
        self.assertEqual(len(first['sources']), 2)

    def add(self, title, text):
        with hub.session() as db:
            rid = db.execute("INSERT INTO records(title,body,kind) VALUES(?,?,'document')",
                             (title, text)).lastrowid
            memory.split(db, rid, text)

    def follow_up(self, docs=False):
        # Ask for the whole project to exercise identical and partially deleted source sets.
        hub.ask('Tell me everything about BlueFalcon742', 'stub', self.engine, docs)
        return self.engine.run.call_args.args[1]

    def remove_budget(self):
        with hub.session() as db:
            db.execute("DELETE FROM records WHERE title='budget.txt'")

    def test_partial_deletion(self):
        self.remove_budget()
        messages = self.follow_up()
        self.assertIn('project.txt', str(messages))
        self.assertNotIn('75 lakh', str(messages))
        self.assertNotIn('overview', str(messages))
        self.assertEqual(hub.history()[1]['content'], '75 lakh [1]')

    def test_replacement(self):
        self.remove_budget()
        self.add('budget.txt', 'BlueFalcon742 budget is 90 lakh.')
        messages = self.follow_up()
        self.assertIn('90 lakh', str(messages))
        self.assertNotIn('75 lakh', str(messages))
        self.assertNotIn('overview', str(messages))

    def test_same_sources_only_user_question(self):
        messages = self.follow_up()
        self.assertIn('overview', messages[1]['content'])
        self.assertEqual([m['role'] for m in messages], ['system', 'user', 'user'])

    def test_documents_only(self):
        self.assertNotIn('overview', str(self.follow_up(True)))

    def test_clear_chat(self):
        with hub.session() as db:
            db.execute('DELETE FROM chat')
            self.assertEqual(db.execute('SELECT count(*) FROM turn_sources').fetchone()[0], 0)
        self.assertNotIn('overview', str(self.follow_up()))

    def test_legacy_history(self):
        with hub.session() as db:
            db.execute('DELETE FROM turn_sources')
        self.assertNotIn('overview', str(self.follow_up()))
