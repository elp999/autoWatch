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

    def test_marketcheck_radius_cap(self):
        from providers import marketcheck_radius
        self.assertEqual(marketcheck_radius(150),100)
        self.assertEqual(marketcheck_radius(1000,sandbox=True),1000)
        self.assertEqual(marketcheck_radius(3000,sandbox=True),1000)
        self.assertEqual(marketcheck_radius(3000),100)
        p=main.profiles()[0];p['radius']=3000
        self.assertEqual(params(p)['distance'],3000)
        import json
        with main.db() as c:
            c.execute('UPDATE profiles SET config=? WHERE id=?',(json.dumps(p),p['id']))
        state=main.provider_state('marketcheck_sandbox',p['id'])
        self.assertEqual(state['effective_radius'],1000)
        self.assertTrue(state['radius_capped'])
        self.assertEqual(main.provider_state('auto_dev',p['id'])['effective_radius'],3000)
        self.assertEqual(main.provider_state('marketcheck',p['id'])['effective_radius'],100)
    def test_provider_error_sanitized(self):
        import httpx
        from providers import provider_error
        request=httpx.Request('GET','https://example.invalid')
        response=httpx.Response(422,request=request,text='private response content')
        error=provider_error(httpx.HTTPStatusError('private request content',request=request,response=response))
        self.assertIn('HTTP 422',error)
        self.assertNotIn('private',error)
        self.assertNotIn('example.invalid',error)
    def test_sandbox_provider_isolation(self):
        import asyncio
        from unittest.mock import patch, AsyncMock
        p=main.profiles()[0]
        with patch.multiple(main,MODE='sandbox',MC_DEMO_KEY='fixture-sandbox',MC_KEY='fixture-live',KEY='fixture-auto'), patch.object(main,'fetch_marketcheck',new_callable=AsyncMock) as mc, patch.object(main,'fetch_live',new_callable=AsyncMock) as auto:
            mc.return_value=(demo(p,1),False)
            result=asyncio.run(main.scan(p['id']))
            self.assertEqual(result['matches'],1)
            self.assertEqual(mc.call_args.args[1],'fixture-sandbox')
            self.assertTrue(mc.call_args.kwargs['sandbox'])
            auto.assert_not_called()
    def test_sandbox_notification_isolation(self):
        import asyncio
        from unittest.mock import patch
        p=main.profiles()[0];p['alert_existing']=True
        main.record(p,demo(p,1))
        with patch.multiple(main,MODE='sandbox',WEBHOOK='https://example.invalid'), patch.object(main.httpx,'AsyncClient') as client:
            asyncio.run(main.deliver())
            client.assert_not_called()
            self.assertEqual(main.events()[0]['delivery'],'sandbox')
    def test_marketcheck_request_radius(self):
        import asyncio
        from unittest.mock import patch, MagicMock, AsyncMock
        from providers import fetch_marketcheck
        p=main.profiles()[0];p['radius']=3000
        client=MagicMock();client.get=AsyncMock()
        response=MagicMock();response.json.return_value={'listings':[],'num_found':0}
        client.get.return_value=response
        with patch('providers.httpx.AsyncClient') as factory:
            factory.return_value.__aenter__.return_value=client
            asyncio.run(fetch_marketcheck(p,'mc_test_fixture',1,lambda:None,sandbox=True))
            self.assertEqual(client.get.call_args.kwargs['params']['radius'],1000)
            self.assertEqual(client.get.call_args.args[0],'https://api.sandbox.marketcheck.com/v2/search/car/active')
            with self.assertRaises(RuntimeError):
                asyncio.run(fetch_marketcheck(p,'mc_live_fixture',1,lambda:None,sandbox=True))
            self.assertEqual(client.get.await_count,1)

    def test_provider_quotes_across_scans(self):
        p=main.profiles()[0];p['runs']=1
        a={**demo(p,1)[0],'source':'Auto.dev','price':47399,'url':'https://a.example/car','links':{'Auto.dev':'https://a.example/car'}}
        b={**a,'source':'MarketCheck','price':47574,'url':'https://b.example/car','links':{'MarketCheck':'https://b.example/car'}}
        self.assertEqual(main.record(p,[a]),1)
        self.assertEqual(main.record(p,[b]),0)
        self.assertEqual(main.record(p,[a]),0)
        rows=main.listings(p['id'])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['sources'],['Auto.dev','MarketCheck'])
        self.assertEqual(rows[0]['links'],{'Auto.dev':a['url'],'MarketCheck':b['url']})
        self.assertEqual(rows[0]['observations']['Auto.dev']['price'],47399)
        self.assertEqual(rows[0]['observations']['MarketCheck']['price'],47574)
        self.assertEqual(len(rows[0]['history']),2)
        self.assertEqual(main.record(p,[{**b,'price':47000}]),1)
        event=main.events()[0]
        self.assertEqual(event['kind'],'price_drop')
        self.assertEqual(event['data']['source'],'MarketCheck')
        self.assertEqual(event['data']['previous_price'],47574)
        self.assertEqual(main.record(p,[{**b,'price':46000,'dealer':'Other dealer'}]),0)
    def test_same_scan_multiple_providers(self):
        p=main.profiles()[0];p['alert_existing']=True
        a={**demo(p,1)[0],'source':'Auto.dev','price':45000}
        b={**a,'source':'MarketCheck','price':46000}
        self.assertEqual(main.record(p,[a,b]),1)
        self.assertEqual(len(main.listings(p['id'])),1)
        self.assertEqual(len(main.listings(p['id'])[0]['history']),2)
    def test_legacy_source_history_migration(self):
        import json
        p=main.profiles()[0];v={**demo(p,1)[0],'source':'Auto.dev'}
        with main.db() as c:
            c.execute('DROP TABLE prices')
            c.execute('CREATE TABLE prices(profile INTEGER,vin TEXT,price INTEGER,seen TEXT)')
            c.execute('INSERT INTO prices VALUES(?,?,?,?)',(p['id'],v['vin'],v['price'],main.now()))
            c.execute('INSERT INTO listings VALUES(?,?,?,?,?)',(p['id'],v['vin'],json.dumps(v),main.now(),main.now()))
        main.init();main.init()
        self.assertEqual(main.listings(p['id'])[0]['history'][0]['source'],'Legacy (unknown)')
        p['runs']=1
        self.assertEqual(main.record(p,[{**v,'source':'MarketCheck','price':v['price']-100}]),0)
        self.assertEqual(len(main.listings(p['id'])[0]['observations']),2)
    def test_radius_environment_override(self):
        from unittest.mock import patch
        from providers import marketcheck_radius
        with patch.dict('os.environ',{'MARKETCHECK_MAX_RADIUS':'250','MARKETCHECK_SANDBOX_MAX_RADIUS':'800'}):
            self.assertEqual(marketcheck_radius(500),250)
            self.assertEqual(marketcheck_radius(1000,sandbox=True),800)
