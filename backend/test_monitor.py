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

    def test_minimum_and_legacy(self):
        import json
        p=main.profiles()[0]; p['min_price']=49000
        self.assertFalse(main.matches(p,demo({**p,'min_price':0},1)[0]))
        self.assertEqual(params(p)['retailListing.price'],'49000-50000')
        with main.db() as c:
            config=main.Profile().model_dump();config.pop('min_price')
            c.execute('UPDATE profiles SET config=?',(json.dumps(config),))
        self.assertEqual(main.profiles()[0]['min_price'],0)
    def test_remove_persistent(self):
        import asyncio
        p=main.profiles()[0]; v=demo(p,1)[0]; main.record(p,[v])
        asyncio.run(main.remove_listing(p['id'],v['vin']))
        main.record(p,[v]); self.assertEqual(main.listings(p['id']),[])
        asyncio.run(main.reset_dismissed(p['id']))
        main.record(p,[v]); self.assertEqual(len(main.listings(p['id'])),1)
    def test_links_marketcheck_stale(self):
        from providers import safe_url,normalize_marketcheck
        self.assertEqual(safe_url('javascript:alert(1)'),'')
        self.assertEqual(safe_url('//dealer.example/car'),'https://dealer.example/car')
        p=main.profiles()[0]
        v=normalize_marketcheck({'vin':'12345678901234567','build':{'year':2025,'make':'Volkswagen','model':'Golf R'},'price':45000,'miles':2000,'vdp_url':'https://dealer.example/car'})
        self.assertTrue(main.matches(p,v)); main.record(p,[v])
        with main.db() as c:c.execute("UPDATE listings SET last_seen='2020-01-01T00:00:00+00:00'")
        self.assertTrue(main.listings(p['id'])[0]['stale'])

    def test_independent_provider_budgets(self):
        from unittest.mock import patch
        with patch.dict(main.PROVIDER_DEFAULTS,{'auto_dev':{'label':'Auto.dev','limit':1,'interval':120,'pages':2},'marketcheck':{'label':'MarketCheck','limit':2,'interval':360,'pages':2}}):
            main.charge_provider('auto_dev')
            with self.assertRaises(RuntimeError): main.charge_provider('auto_dev')
            main.charge_provider('marketcheck')
            self.assertEqual(main.provider_calls('auto_dev'),1)
            self.assertEqual(main.provider_calls('marketcheck'),1)
    def test_provider_schedule(self):
        p=main.profiles()[0]
        self.assertTrue(main.provider_due(p['id'],'auto_dev'))
        main.save_provider_run(p['id'],'auto_dev',main.now(),True,'',3)
        self.assertFalse(main.provider_due(p['id'],'auto_dev'))
        self.assertTrue(main.provider_due(p['id'],'marketcheck'))
    def test_provider_settings_persist(self):
        import asyncio
        from unittest.mock import patch
        with patch.object(main,'MODE','live'):
            asyncio.run(main.set_provider('auto_dev',main.ProviderSettings(enabled=False,limit=1000,interval=120,pages=2)))
            self.assertFalse(main.provider_settings('auto_dev')['enabled'])
            self.assertEqual(main.provider_settings('auto_dev')['interval'],120)
