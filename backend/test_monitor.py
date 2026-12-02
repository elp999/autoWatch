import tempfile, unittest
from pathlib import Path
import main
from providers import demo,params,normalize
class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.old=main.DB;main.DB=Path(self.tmp.name)/'test.sqlite3';main.init()
    def tearDown(self): main.DB=self.old;self.tmp.cleanup()
    def test_baseline_dedupe_price(self):
        p=main.profiles()[0]; self.assertEqual(main.record(p,demo(p,1)),0);p['runs']=1
        self.assertEqual(main.record(p,demo(p,2)),2); self.assertEqual(main.record(p,demo(p,2)),0)
        self.assertEqual(len(main.listings(p['id'])),2);self.assertEqual(len(main.events()),2)
    def test_budget(self):
        old=main.LIMIT;main.LIMIT=1
        try:
            main.charge()
            with self.assertRaises(RuntimeError):main.charge()
        finally:main.LIMIT=old
    def test_provider(self):
        p=main.profiles()[0];self.assertEqual(params(p)['zip'],'07047');self.assertEqual(params(p)['retailListing.miles'],'0-5000')
        v=normalize({'vehicle':{'vin':'12345678901234567','year':2025,'make':'Volkswagen','model':'Golf R'},'retailListing':{'price':45000,'miles':2000}})
        self.assertTrue(main.matches(p,v));v['miles']=6000;self.assertFalse(main.matches(p,v))
