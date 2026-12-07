import asyncio, os, sqlite3, json, logging
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from dotenv import load_dotenv
import httpx
from providers import fetch_live, fetch_marketcheck, demo, safe_url, marketcheck_radius, provider_error
ROOT=Path(__file__).resolve().parent.parent
load_dotenv(ROOT/'.env')
MODE=os.getenv('MODE','demo')
if MODE not in ('demo','sandbox','live'): raise RuntimeError('MODE must be demo, sandbox or live')
DB=Path(os.getenv('DB_PATH',str(ROOT/f'{MODE}.sqlite3')))
KEY=os.getenv('AUTO_DEV_API_KEY',''); WEBHOOK=os.getenv('DISCORD_WEBHOOK_URL','')
MC_KEY=os.getenv('MARKETCHECK_API_KEY','')
MC_DEMO_KEY=os.getenv('MARKETCHECK_API_DEMO','')
LIMIT=int(os.getenv('MONTHLY_REQUEST_LIMIT','1000')); MAX_PAGES=max(1,int(os.getenv('MAX_PAGES','2')))
PROVIDER_DEFAULTS={
    'auto_dev':{'label':'Auto.dev','limit':int(os.getenv('AUTO_DEV_MONTHLY_LIMIT','1000')),'interval':int(os.getenv('AUTO_DEV_INTERVAL','120')),'pages':int(os.getenv('AUTO_DEV_MAX_PAGES','2'))},
    'marketcheck':{'label':'MarketCheck','limit':int(os.getenv('MARKETCHECK_MONTHLY_LIMIT','500')),'interval':int(os.getenv('MARKETCHECK_INTERVAL','360')),'pages':int(os.getenv('MARKETCHECK_MAX_PAGES','2'))},
    'marketcheck_sandbox':{'label':'MarketCheck Sandbox','limit':500,'interval':360,'pages':2}
}
class ProviderSettings(BaseModel):
    enabled:bool=True
    limit:int=Field(ge=1,le=1000000)
    interval:int=Field(ge=1,le=1440)
    pages:int=Field(ge=1,le=20)
def mode_providers():
    return ['auto_dev','marketcheck'] if MODE=='live' else ['marketcheck_sandbox'] if MODE=='sandbox' else []
def provider_key(name):
    return {'auto_dev':KEY,'marketcheck':MC_KEY,'marketcheck_sandbox':MC_DEMO_KEY}.get(name,'')
lock=asyncio.Lock(); log=logging.getLogger('autowatch')
def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
class Profile(BaseModel):
    name:str=Field(default='MK8.5 Golf R',min_length=1,max_length=100)
    make:str=Field(default='Volkswagen',min_length=1,max_length=80)
    model:str=Field(default='Golf R',min_length=1,max_length=80)
    trim:str=Field(default='',max_length=80)
    transmission:str=Field(default='',max_length=80)
    min_year:int=Field(default=2025,ge=1900,le=2100)
    max_year:int=Field(default=2027,ge=1900,le=2100)
    min_price:int=Field(default=0,ge=0)
    max_price:int=Field(default=50000,gt=0)
    max_miles:int=Field(default=5000,ge=0)
    zip:str=Field(default='07047',pattern=r'^\d{5}$')
    radius:int=Field(default=150,ge=1,le=3000)
    interval:int=Field(default=60,ge=1,le=1440)
    enabled:bool=True
    alert_existing:bool=False
    @model_validator(mode='after')
    def years(self):
        if self.min_year>self.max_year: raise ValueError('Minimum year exceeds maximum year')
        if self.min_price>self.max_price: raise ValueError('Minimum price exceeds maximum price')
        return self
@contextmanager
def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
    try:
        with c: yield c
    finally: c.close()
def init():
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS profiles(id INTEGER PRIMARY KEY AUTOINCREMENT, config TEXT NOT NULL,last_run TEXT, runs INTEGER DEFAULT 0,error TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS listings(profile INTEGER,vin TEXT,data TEXT,first_seen TEXT,last_seen TEXT,PRIMARY KEY(profile,vin));
        CREATE TABLE IF NOT EXISTS prices(profile INTEGER,vin TEXT,price INTEGER,seen TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,profile INTEGER,vin TEXT,kind TEXT,data TEXT,created TEXT,delivery TEXT DEFAULT 'pending');
        CREATE TABLE IF NOT EXISTS dismissed(profile INTEGER,vin TEXT,PRIMARY KEY(profile,vin));
        CREATE TABLE IF NOT EXISTS usage(month TEXT PRIMARY KEY,calls INTEGER);
        CREATE TABLE IF NOT EXISTS provider_settings(provider TEXT PRIMARY KEY,config TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS provider_usage(provider TEXT,month TEXT,calls INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(provider,month));
        CREATE TABLE IF NOT EXISTS provider_runs(profile INTEGER,provider TEXT,last_attempt TEXT,last_success TEXT,error TEXT DEFAULT '',matches INTEGER DEFAULT 0,PRIMARY KEY(profile,provider));
        CREATE TABLE IF NOT EXISTS migrations(name TEXT PRIMARY KEY);''')
        if 'source' not in {r['name'] for r in c.execute('PRAGMA table_info(prices)')}:
            c.execute("ALTER TABLE prices ADD COLUMN source TEXT NOT NULL DEFAULT 'Legacy (unknown)'")
        # Legacy shared counts cannot be attributed; reserve against each provider once.
        if c.execute("INSERT OR IGNORE INTO migrations VALUES('provider_usage_v1')").rowcount:
            for name in mode_providers():
                c.execute('INSERT OR IGNORE INTO provider_usage SELECT ?,month,calls FROM usage',(name,))

        if not c.execute('SELECT 1 FROM profiles').fetchone():
            default=Profile(enabled=MODE!='sandbox')
            c.execute('INSERT INTO profiles(config) VALUES(?)',(default.model_dump_json(),))
def charge():
    month=now()[:7]
    with db() as c:
        c.execute('INSERT OR IGNORE INTO usage VALUES(?,0)',(month,))
        if not c.execute('UPDATE usage SET calls=calls+1 WHERE month=? AND calls<?',(month,LIMIT)).rowcount: raise RuntimeError('Monthly API request budget reached')
def provider_settings(name):
    defaults=PROVIDER_DEFAULTS[name]
    with db() as c: row=c.execute('SELECT config FROM provider_settings WHERE provider=?',(name,)).fetchone()
    return ProviderSettings(**(json.loads(row[0]) if row else {**defaults,'enabled':True})).model_dump()

def provider_calls(name):
    with db() as c: row=c.execute('SELECT calls FROM provider_usage WHERE provider=? AND month=?',(name,now()[:7])).fetchone()
    return row[0] if row else 0

def charge_provider(name):
    limit=provider_settings(name)['limit']
    month=now()[:7]
    with db() as c:
        c.execute('INSERT OR IGNORE INTO provider_usage VALUES(?,?,0)',(name,month))
        if not c.execute('UPDATE provider_usage SET calls=calls+1 WHERE provider=? AND month=? AND calls<?',(name,month,limit)).rowcount:
            raise RuntimeError('Monthly provider request budget reached')

def provider_run(pid,name):
    with db() as c: row=c.execute('SELECT * FROM provider_runs WHERE profile=? AND provider=?',(pid,name)).fetchone()
    return dict(row) if row else {}

def next_due(pid,name):
    attempt=provider_run(pid,name).get('last_attempt')
    return datetime.fromisoformat(attempt)+timedelta(minutes=provider_settings(name)['interval']) if attempt else None

def provider_due(pid,name):
    due=next_due(pid,name)
    return due is None or due<=datetime.now(timezone.utc)

def provider_state(name,pid=None):
    settings=provider_settings(name); calls=provider_calls(name); configured=bool(provider_key(name))
    runs=provider_run(pid,name) if pid is not None else {}
    due=next_due(pid,name) if pid is not None else None
    profile=next((p for p in profiles() if p['id']==pid),None) if pid is not None else None
    requested=profile['radius'] if profile else None
    effective=marketcheck_radius(requested,sandbox=name=='marketcheck_sandbox') if requested is not None and name.startswith('marketcheck') else requested
    return {'requested_radius':requested,'effective_radius':effective,'radius_capped':requested is not None and effective<requested,'id':name,'label':PROVIDER_DEFAULTS[name]['label'],**settings,'configured':configured,'calls':calls,'exhausted':calls>=settings['limit'],'last_attempt':runs.get('last_attempt'),'last_success':runs.get('last_success'),'next_scan':due.isoformat() if due else None,'error':runs.get('error',''),'matches':runs.get('matches',0)}

def save_provider_run(pid,name,attempt,success,error,matches=0):
    with db() as c:
        c.execute("""INSERT INTO provider_runs(profile,provider,last_attempt,last_success,error,matches) VALUES(?,?,?,?,?,?)
        ON CONFLICT(profile,provider) DO UPDATE SET last_attempt=excluded.last_attempt,last_success=COALESCE(excluded.last_success,provider_runs.last_success),error=excluded.error,matches=CASE WHEN excluded.last_success IS NULL THEN provider_runs.matches ELSE excluded.matches END""",(pid,name,attempt,now() if success else None,error,matches))

def profiles():
    with db() as c: return [{**Profile(**json.loads(r['config'])).model_dump(),**{k:r[k] for k in ('id','last_run','runs','error')}} for r in c.execute('SELECT * FROM profiles ORDER BY id')]
def matches(p,v):
    return p['make'].casefold()==str(v['make']).casefold() and p['model'].casefold()==str(v['model']).casefold() and (not p['trim'] or p['trim'].casefold()==str(v['trim']).casefold()) and (not p['transmission'] or p['transmission'].casefold() in str(v['transmission']).casefold()) and p['min_year']<=v['year']<=p['max_year'] and 0<v['price'] and p.get('min_price',0)<=v['price']<=p['max_price'] and 0<=v['miles']<=p['max_miles']
def source_observations(v,seen):
    # Legacy rows only establish the primary source; do not invent prices for
    # alternate links or attribute historical prices to a particular provider.
    if isinstance(v.get('observations'),dict) and v['observations']:
        return v['observations']
    source=v.get('source') or 'Legacy (unknown)'
    return {source:{k:x for k,x in v.items() if k not in ('observations','sources','history','first_seen','stale')} | {'last_seen':seen}}

def combine_observations(observations,links,p):
    eligible=[v for v in observations.values() if matches(p,v)]
    if not eligible: return None
    # Show the most recently observed matching quote; ties prefer a lower price.
    primary=max(eligible,key=lambda v:(v.get('last_seen',''),-v['price'],v.get('source','')))
    return {**primary,'links':links,'sources':sorted(set(observations)|set(links)),
            'observations':observations}

def record(p,items):
    stamp=now(); count=0; groups={}
    for v in items:
        if not matches(p,v): continue
        source=v.get('source') or 'Legacy (unknown)'
        group=groups.setdefault(v['vin'],{})
        # One observation per provider per scan; choose a deterministic quote.
        if source not in group or v['price']<group[source]['price']:
            group[source]=v
    with db() as c:
        for vin,group in groups.items():
            if c.execute('SELECT 1 FROM dismissed WHERE profile=? AND vin=?',(p['id'],vin)).fetchone(): continue
            old=c.execute('SELECT * FROM listings WHERE profile=? AND vin=?',(p['id'],vin)).fetchone()
            prior=json.loads(old['data']) if old else {}
            observations=dict(source_observations(prior,old['last_seen'])) if old else {}
            links=dict(prior.get('links',{}))
            drops=[]
            for source,v in group.items():
                previous=observations.get(source)
                previous_price=previous['price'] if previous else None
                # Do not compare two different sellers' prices.
                same_dealer=bool(previous and previous.get('dealer') and v.get('dealer') and previous['dealer'].strip().casefold()==v['dealer'].strip().casefold())
                links.update({k:u for k,val in v.get('links',{}).items() if (u:=safe_url(val))})
                if (url:=safe_url(v.get('url'))): links[source]=url
                observation={**v,'source':source,'last_seen':stamp}
                if not observation.get('url') and previous and same_dealer:
                    observation['url']=safe_url(previous.get('url'))
                observations[source]=observation
                if previous_price!=v['price'] or (previous and not same_dealer and previous.get('dealer')!=v.get('dealer')):
                    c.execute('INSERT INTO prices(profile,vin,price,seen,source) VALUES(?,?,?,?,?)',(p['id'],vin,v['price'],stamp,source))
                if same_dealer and v['price']<previous_price:
                    drops.append({**observation,'previous_price':previous_price})
            combined=combine_observations(observations,links,p)
            c.execute('INSERT INTO listings VALUES(?,?,?,?,?) ON CONFLICT(profile,vin) DO UPDATE SET data=excluded.data,last_seen=excluded.last_seen',(p['id'],vin,json.dumps(combined),stamp,stamp))
            if p['runs'] or p['alert_existing']:
                alerts=[('new',{**combined,'previous_price':None})] if not old else [('price_drop',v) for v in drops]
                for kind,data in alerts:
                    c.execute('INSERT INTO events(profile,vin,kind,data,created) VALUES(?,?,?,?,?)',(p['id'],vin,kind,json.dumps(data),stamp)); count+=1
    return count
async def deliver():
    with db() as c: events=c.execute("SELECT * FROM events WHERE delivery='pending' ORDER BY id LIMIT 25").fetchall()
    for e in events:
        status=MODE if MODE!='live' else 'not configured' if not WEBHOOK else 'sent'
        if status=='sent':
            v=json.loads(e['data']); title='New matching vehicle' if e['kind']=='new' else 'Price drop'
            embed={'title':title,'description':f"{v['year']} {v['make']} {v['model']}\n${v['price']:,} • {v['miles']:,} miles\n{v['dealer']}\nVIN: {v['vin']}\nProvider: {v.get('source','Unknown')}",'color':3447003}
            embed['url']=safe_url(v.get('url')) or 'https://www.google.com/search?q='+v['vin']
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    response=await client.post(WEBHOOK,json={'embeds':[embed],'allowed_mentions':{'parse':[]}}); response.raise_for_status()
            except Exception: break # retain pending for retry, do not log secret URL
        with db() as c: c.execute('UPDATE events SET delivery=? WHERE id=?',(status,e['id']))
async def scan(pid,only=None,scheduled=False):
    async with lock:
        p=next((x for x in profiles() if x['id']==pid),None)
        if not p: raise HTTPException(404,'Profile not found')
        try:
            items=[]; truncated=False; warnings=[]; successful=0
            if MODE=='demo':
                if only: raise HTTPException(400,'Demo mode has no external providers')
                items=demo(p,p['runs']+1); successful=1
            else:
                if only and only not in mode_providers(): raise HTTPException(404,'Provider unavailable in this mode')
                for name in mode_providers():
                    if only and name!=only: continue
                    state=provider_state(name,pid)
                    if not state['configured'] or not state['enabled'] or state['exhausted']:
                        if only: warnings.append(state['label']+': not configured, paused or budget exhausted')
                        continue
                    if scheduled and not provider_due(pid,name): continue
                    attempt=now()
                    try:
                        provider=fetch_live if name=='auto_dev' else fetch_marketcheck
                        kwargs={'sandbox':True} if name=='marketcheck_sandbox' else {}
                        pages=min(state['pages'],state['limit']-state['calls'])
                        found,cap=await provider(p,provider_key(name),pages,lambda:charge_provider(name),**kwargs)
                        items.extend(found); truncated|=cap; successful+=1
                        save_provider_run(pid,name,attempt,True,'Page cap reached' if cap else '',sum(matches(p,v) for v in found))
                    except Exception as exc:
                        message=provider_error(exc)
                        warnings.append(state['label']+': '+message)
                        save_provider_run(pid,name,attempt,False,message)
                if not successful:
                    if scheduled and not warnings: return {'matches':0,'events':0,'skipped':True}
                    raise RuntimeError('; '.join(warnings) or 'No enabled, configured providers with remaining budget')
            with db() as c:
                dismissed={r['vin'] for r in c.execute('SELECT vin FROM dismissed WHERE profile=?',(pid,))}
            items=[v for v in items if v['vin'] not in dismissed and matches(p,v)]
            count=record(p,items)
            unique_count=len({v['vin'] for v in items})
            with db() as c: c.execute('UPDATE profiles SET last_run=?,runs=runs+1,error=? WHERE id=?',(now(),'; '.join(warnings+(['Page cap reached; results may be incomplete'] if truncated else [])),pid))
            await deliver(); return {'matches':unique_count,'events':count,'truncated':truncated}
        except HTTPException: raise
        except Exception as e:
            msg=str(e) if isinstance(e,RuntimeError) else f'Provider error: {type(e).__name__}'
            with db() as c: c.execute('UPDATE profiles SET last_run=?,error=? WHERE id=?',(now(),msg,pid))
            raise HTTPException(502,msg)
async def scheduler():
    while True:
        for p in profiles():
            due=(not p['last_run'] or (datetime.now(timezone.utc)-datetime.fromisoformat(p['last_run'])).total_seconds()>=p['interval']*60) if MODE=='demo' else any(provider_state(n)['configured'] and provider_state(n)['enabled'] and not provider_state(n)['exhausted'] and provider_due(p['id'],n) for n in mode_providers())
            if p['enabled'] and due:
                try: await scan(p['id'],scheduled=True)
                except HTTPException: pass
        async with lock: await deliver()
        await asyncio.sleep(15)
@asynccontextmanager
async def lifespan(app):
    init(); task=asyncio.create_task(scheduler())
    try: yield
    finally:
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass
app=FastAPI(title='AutoWatch',lifespan=lifespan)
@app.get('/api/status')
def status():
    with db() as c:
        row=c.execute('SELECT calls FROM usage WHERE month=?',(now()[:7],)).fetchone()
        return {'mode':MODE,'calls':sum(provider_calls(n) for n in mode_providers()),'limit':sum(provider_settings(n)['limit'] for n in mode_providers()),'webhook':MODE=='live' and bool(WEBHOOK),'api_key':MODE=='live' and bool(KEY),'providers':{'Auto.dev':MODE=='live' and bool(KEY),'MarketCheck':MODE=='live' and bool(MC_KEY),'MarketCheck Sandbox':MODE=='sandbox' and bool(MC_DEMO_KEY)},'busy':lock.locked()}
@app.get('/api/providers')
def get_providers(pid:int|None=None):
    return [provider_state(n,pid) for n in mode_providers()]
@app.put('/api/providers/{name}')
async def set_provider(name:str,settings:ProviderSettings):
    if name not in mode_providers(): raise HTTPException(404,'Provider unavailable in this mode')
    async with lock:
        with db() as c: c.execute('INSERT INTO provider_settings VALUES(?,?) ON CONFLICT(provider) DO UPDATE SET config=excluded.config',(name,settings.model_dump_json()))
    return {'ok':True}
@app.post('/api/scan/{pid}/{name}')
async def run_provider(pid:int,name:str): return await scan(pid,only=name)
@app.get('/api/profiles')
def get_profiles(): return profiles()
@app.post('/api/profiles')
async def create(p:Profile):
    with db() as c: return {'id':c.execute('INSERT INTO profiles(config) VALUES(?)',(p.model_dump_json(),)).lastrowid}
@app.put('/api/profiles/{pid}')
async def update(pid:int,p:Profile):
    async with lock:
        with db() as c:
            if not c.execute('UPDATE profiles SET config=?,last_run=NULL WHERE id=?',(p.model_dump_json(),pid)).rowcount: raise HTTPException(404)
    return {'ok':True}
@app.delete('/api/profiles/{pid}')
async def delete(pid:int):
    async with lock:
        with db() as c:
            for table in ('listings','prices','events','dismissed','provider_runs'): c.execute(f'DELETE FROM {table} WHERE profile=?',(pid,))
            c.execute('DELETE FROM profiles WHERE id=?',(pid,))
    return {'ok':True}
@app.post('/api/scan/{pid}')
async def run(pid:int): return await scan(pid)
@app.get('/api/listings/{pid}')
def listings(pid:int):
    p=next((x for x in profiles() if x['id']==pid),None)
    if not p: return []
    result=[]
    with db() as c:
        for r in c.execute('SELECT * FROM listings WHERE profile=? ORDER BY first_seen DESC',(pid,)):
            stored=json.loads(r['data'])
            observations=source_observations(stored,r['last_seen'])
            v=combine_observations(observations,stored.get('links',{}),p)
            if not v: continue
            v['observations']={source:{**quote,'url':safe_url(quote.get('url')),'links':{k:u for k,val in quote.get('links',{}).items() if (u:=safe_url(val))}} for source,quote in observations.items()}
            age=(datetime.now(timezone.utc)-datetime.fromisoformat(r['last_seen'])).total_seconds()
            v['url']=safe_url(v.get('url'))
            v['links']={k:u for k,val in v.get('links',{}).items() if (u:=safe_url(val))}
            v.update(first_seen=r['first_seen'],last_seen=r['last_seen'],stale=age>max(86400,p['interval']*180),history=[dict(x) for x in c.execute('SELECT price,seen,source FROM prices WHERE profile=? AND vin=? ORDER BY seen,rowid',(pid,r['vin']))])
            result.append(v)
    return result
@app.delete('/api/listings/{pid}/{vin}')
async def remove_listing(pid:int,vin:str):
    async with lock:
        with db() as c:
            if not c.execute('SELECT 1 FROM profiles WHERE id=?',(pid,)).fetchone(): raise HTTPException(404,'Profile not found')
            c.execute('INSERT OR IGNORE INTO dismissed VALUES(?,?)',(pid,vin.upper()))
            for table in ('listings','prices'): c.execute(f'DELETE FROM {table} WHERE profile=? AND vin=?',(pid,vin.upper()))
            c.execute("UPDATE events SET delivery='dismissed' WHERE profile=? AND vin=? AND delivery='pending'",(pid,vin.upper()))
    return {'ok':True}
@app.delete('/api/dismissed/{pid}')
async def reset_dismissed(pid:int):
    async with lock:
        with db() as c: c.execute('DELETE FROM dismissed WHERE profile=?',(pid,))
    return {'ok':True}
@app.get('/api/events')
def events():
    with db() as c: return [{**dict(r),'data':json.loads(r['data'])} for r in c.execute('SELECT * FROM events ORDER BY id DESC LIMIT 100')]
if (ROOT/'frontend/dist').is_dir(): app.mount('/',StaticFiles(directory=ROOT/'frontend/dist',html=True),name='frontend')
