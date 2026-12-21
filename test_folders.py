import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import folders
import monitor
import hub
import memory


class Folders(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()/'Watch'
        self.root.mkdir()
        self.doc=self.root/'note.txt'
        self.doc.write_text('vehicle')
        self.data=self.root.parent/'data'
        for f in (patch.object(hub,'DATA',self.data),patch.object(hub,'DB',self.data/'test.db'),
                  patch.object(memory,'version',return_value=None)):
            f.start()
            self.addCleanup(f.stop)
        with hub.session() as db: memory.migrate(db)
        self.sync=self.create()
        self.sync.change('add',dict(path=str(self.root)))
        self.sync.cycle()

    def create(self,period=300):
        s=folders.Sync(hub.session,hub.connect,self.data,period)
        self.addCleanup(s.close)
        return s

    def find(self,q):
        return memory.search(hub.connect,q)['sources']

    def wait(self,q):
        until=time.monotonic()+6
        while time.monotonic()<until:
            if self.find(q):return
            time.sleep(.05)
        self.fail('Timed out waiting for '+q)

    def test_offline_restart(self):
        self.sync.close()
        self.doc.write_text('revised')
        (self.root/'nested').mkdir()
        (self.root/'nested/new.txt').write_text('tulip')
        s=self.create()
        s.worker.start()
        self.wait('revised')
        self.assertTrue(self.find('tulip'))
        self.assertFalse(self.find('vehicle'))

    def test_event_trigger(self):
        self.sync.worker.start()
        self.doc.write_text('cactus')
        self.sync.wake.set()
        self.wait('cactus')

    @unittest.skipUnless(monitor.BACKEND,'Native backend required')
    def test_native_change(self):
        self.sync.worker.start()
        time.sleep(2)
        self.assertTrue(self.sync.status()['roots'][0]['live'])
        self.doc.write_text('sapphire')
        self.wait('sapphire')

    @unittest.skipUnless(monitor.BACKEND,'Native backend required')
    def test_nested_move_delete(self):
        self.sync.worker.start()
        nested=self.root/'new'/'deep'
        nested.mkdir(parents=True)
        doc=nested/'first.txt'
        doc.write_text('sunlight')
        self.wait('sunlight')
        time.sleep(1)
        doc=doc.rename(nested/'second.txt')
        doc.write_text('moonstone')
        self.wait('moonstone')
        self.assertIn('second.txt',self.find('moonstone')[0]['title'])
        doc.unlink()
        until=time.monotonic()+6
        while time.monotonic()<until and self.find('moonstone'): time.sleep(.05)
        self.assertFalse(self.find('moonstone'))

    def test_overflow(self):
        self.assertTrue(monitor.rebuild_needed(monitor.HEADER.pack(-1,0x4000,0,0)))
        self.assertFalse(monitor.rebuild_needed(monitor.HEADER.pack(1,8,0,0)))

    @patch.object(monitor,'BACKEND',None)
    def test_periodic(self):
        self.sync.close()
        self.sync=self.create()

        self.sync.period=.15
        self.sync.worker.start()
        time.sleep(.25)
        self.doc.write_text('garden')
        self.wait('garden')

    def test_duplicates_and_deletion(self):
        copy=self.root/'copy.txt'
        copy.write_bytes(self.doc.read_bytes())
        self.sync.cycle()
        self.assertEqual(len(self.find('vehicle')),1)
        self.doc.unlink()
        self.sync.cycle()
        self.assertIn('copy.txt',self.find('vehicle')[0]['title'])
        copy.unlink()
        self.sync.cycle()
        self.assertFalse(self.find('vehicle'))

    def test_pause_remove(self):
        self.sync.change('pause',dict(id=1))
        self.doc.write_text('newtext')
        self.sync.cycle()
        self.assertFalse(self.find('newtext'))
        self.sync.change('resume',dict(id=1))
        self.sync.cycle()
        self.assertTrue(self.find('newtext'))
        self.sync.change('remove',dict(id=1))
        self.assertFalse(self.find('newtext'))
        self.assertEqual(self.doc.read_text(),'newtext')

    def test_missing(self):
        self.sync.close()
        self.root.rename(self.root.parent/'offline')
        self.sync=self.create()
        self.sync.cycle()
        self.assertTrue(self.find('vehicle'))
        self.assertIn('Unavailable',self.sync.status()['roots'][0]['note'])

    def test_boundaries(self):
        for path in (self.root,self.data,self.root.parent):
            with self.assertRaises(ValueError):self.sync.change('add',dict(path=str(path)))
        other=self.root.parent/'external.txt'
        other.write_text('secret')
        try:(self.root/'linked.txt').symlink_to(other)
        except OSError:self.skipTest('Symlinks unavailable')
        self.sync.cycle()
        self.assertFalse(self.find('secret'))

    def test_office(self):
        try:
            import openpyxl,docx
        except ImportError:self.skipTest('Install openpyxl and python-docx')
        book=openpyxl.Workbook()
        book.active['A1']='lemon'
        book.save(self.root/'fruit.xlsx')
        doc=docx.Document()
        doc.add_paragraph('orange')
        doc.save(self.root/'fruit.docx')
        self.sync.cycle()
        self.assertTrue(self.find('orange'))
        self.assertTrue(self.find('lemon'))
