import asyncio, os, sqlite3, json, logging
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from dotenv import load_dotenv
import httpx
from providers import fetch_live, fetch_marketcheck, demo, safe_url
ROOT=Path(__file__).resolve().parent.parent
load_dotenv(ROOT/'.env')
MODE=os.getenv('MODE','demo')
if MODE not in ('demo','sandbox','live'): raise RuntimeError('MODE must be demo, sandbox or live')
DB=Path(os.getenv('DB_PATH',str(ROOT/f'{MODE}.sqlite3')))
KEY=os.getenv('AUTO_DEV_API_KEY',''); WEBHOOK=os.getenv('DISCORD_WEBHOOK_URL','')
MC_KEY=os.getenv('MARKETCHECK_API_KEY','')
MC_DEMO_KEY=os.getenv('MARKETCHECK_API_DEMO','')
LIMIT=int(os.getenv('MONTHLY_REQUEST_LIMIT','1000')); MAX_PAGES=max(1,int(os.getenv('MAX_PAGES','2')))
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
        CREATE TABLE IF NOT EXISTS usage(month TEXT PRIMARY KEY,calls INTEGER);''')
        if not c.execute('SELECT 1 FROM profiles').fetchone():
            default=Profile(enabled=MODE!='sandbox')
            c.execute('INSERT INTO profiles(config) VALUES(?)',(default.model_dump_json(),))
def charge():
    month=now()[:7]
    with db() as c:
        c.execute('INSERT OR IGNORE INTO usage VALUES(?,0)',(month,))
        if not c.execute('UPDATE usage SET calls=calls+1 WHERE month=? AND calls<?',(month,LIMIT)).rowcount: raise RuntimeError('Monthly API request budget reached')
def profiles():
    with db() as c: return [{**Profile(**json.loads(r['config'])).model_dump(),**{k:r[k] for k in ('id','last_run','runs','error')}} for r in c.execute('SELECT * FROM profiles ORDER BY id')]
def matches(p,v):
    return p['make'].casefold()==str(v['make']).casefold() and p['model'].casefold()==str(v['model']).casefold() and (not p['trim'] or p['trim'].casefold()==str(v['trim']).casefold()) and (not p['transmission'] or p['transmission'].casefold() in str(v['transmission']).casefold()) and p['min_year']<=v['year']<=p['max_year'] and 0<v['price'] and p.get('min_price',0)<=v['price']<=p['max_price'] and 0<=v['miles']<=p['max_miles']
def record(p,items):
    stamp=now(); count=0
    with db() as c:
        for v in items:
            if not matches(p,v): continue
            vin=v['vin']
            if c.execute('SELECT 1 FROM dismissed WHERE profile=? AND vin=?',(p['id'],vin)).fetchone(): continue
            old=c.execute('SELECT * FROM listings WHERE profile=? AND vin=?',(p['id'],vin)).fetchone()
            previous=json.loads(old['data'])['price'] if old else None
            c.execute('INSERT INTO listings VALUES(?,?,?,?,?) ON CONFLICT(profile,vin) DO UPDATE SET data=excluded.data,last_seen=excluded.last_seen',(p['id'],vin,json.dumps(v),stamp,stamp))
            if previous!=v['price']: c.execute('INSERT INTO prices VALUES(?,?,?,?)',(p['id'],vin,v['price'],stamp))
            kind='new' if old is None else 'price_drop' if v['price']<previous else None
            if kind and (p['runs'] or p['alert_existing']):
                c.execute('INSERT INTO events(profile,vin,kind,data,created) VALUES(?,?,?,?,?)',(p['id'],vin,kind,json.dumps({**v,'previous_price':previous}),stamp)); count+=1
    return count
async def deliver():
    with db() as c: events=c.execute("SELECT * FROM events WHERE delivery='pending' ORDER BY id LIMIT 25").fetchall()
    for e in events:
        status=MODE if MODE!='live' else 'not configured' if not WEBHOOK else 'sent'
        if status=='sent':
            v=json.loads(e['data']); title='New matching vehicle' if e['kind']=='new' else 'Price drop'
            embed={'title':title,'description':f"{v['year']} {v['make']} {v['model']}\n${v['price']:,} • {v['miles']:,} miles\n{v['dealer']}\nVIN: {v['vin']}",'color':3447003}
            embed['url']=safe_url(v.get('url')) or 'https://www.google.com/search?q='+v['vin']
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    response=await client.post(WEBHOOK,json={'embeds':[embed],'allowed_mentions':{'parse':[]}}); response.raise_for_status()
            except Exception: break # retain pending for retry, do not log secret URL
        with db() as c: c.execute('UPDATE events SET delivery=? WHERE id=?',(status,e['id']))
async def scan(pid):
    async with lock:
        p=next((x for x in profiles() if x['id']==pid),None)
        if not p: raise HTTPException(404,'Profile not found')
        try:
            items=[]; truncated=False; warnings=[]; successful=0
            if MODE=='demo': items=demo(p,p['runs']+1); successful=1
            elif MODE=='sandbox':
                if not MC_DEMO_KEY: raise RuntimeError('Set MARKETCHECK_API_DEMO in .env')
                items,truncated=await fetch_marketcheck(p,MC_DEMO_KEY,MAX_PAGES,charge,sandbox=True)
                successful=1
            else:
                for label,key,provider in [('Auto.dev',KEY,fetch_live),('MarketCheck',MC_KEY,fetch_marketcheck)]:
                    if not key: continue
                    try:
                        found,cap=await provider(p,key,MAX_PAGES,charge)
                        items.extend(found); truncated|=cap; successful+=1
                    except Exception as exc:
                        warnings.append(f'{label}: '+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__))
                if not successful: raise RuntimeError('; '.join(warnings) or 'Configure an inventory API key')
            unique={}
            for v in items:
                if not matches(p,v): continue
                old=unique.get(v['vin'])
                if old:
                    links={**old.get('links',{}),**v.get('links',{})}
                    if (not old.get('url') and v.get('url')) or (v.get('url') and v['price']<old['price']): unique[v['vin']]=v
                    unique[v['vin']]['links']=links
                else: unique[v['vin']]=v
            with db() as c:
                dismissed={r['vin'] for r in c.execute('SELECT vin FROM dismissed WHERE profile=?',(pid,))}
            items=[v for vin,v in unique.items() if vin not in dismissed]
            count=record(p,items)
            with db() as c: c.execute('UPDATE profiles SET last_run=?,runs=runs+1,error=? WHERE id=?',(now(),'; '.join(warnings+(['Page cap reached; results may be incomplete'] if truncated else [])),pid))
            await deliver(); return {'matches':len(items),'events':count,'truncated':truncated}
        except Exception as e:
            msg=str(e) if isinstance(e,RuntimeError) else f'Provider error: {type(e).__name__}'
            with db() as c: c.execute('UPDATE profiles SET last_run=?,error=? WHERE id=?',(now(),msg,pid))
            raise HTTPException(502,msg)
async def scheduler():
    while True:
        for p in profiles():
            if p['enabled'] and (not p['last_run'] or (datetime.now(timezone.utc)-datetime.fromisoformat(p['last_run'])).total_seconds()>=p['interval']*60):
                try: await scan(p['id'])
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
        return {'mode':MODE,'calls':row[0] if row else 0,'limit':LIMIT,'webhook':MODE=='live' and bool(WEBHOOK),'api_key':MODE=='live' and bool(KEY),'providers':{'Auto.dev':MODE=='live' and bool(KEY),'MarketCheck':MODE=='live' and bool(MC_KEY),'MarketCheck Sandbox':MODE=='sandbox' and bool(MC_DEMO_KEY)},'busy':lock.locked()}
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
            for table in ('listings','prices','events','dismissed'): c.execute(f'DELETE FROM {table} WHERE profile=?',(pid,))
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
            v=json.loads(r['data'])
            if not matches(p,v): continue
            age=(datetime.now(timezone.utc)-datetime.fromisoformat(r['last_seen'])).total_seconds()
            v['url']=safe_url(v.get('url'))
            v['links']={k:u for k,val in v.get('links',{}).items() if (u:=safe_url(val))}
            v.update(first_seen=r['first_seen'],last_seen=r['last_seen'],stale=age>max(86400,p['interval']*180),history=[dict(x) for x in c.execute('SELECT price,seen FROM prices WHERE profile=? AND vin=? ORDER BY seen',(pid,r['vin']))])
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
