import httpx, os
from urllib.parse import urlsplit

def marketcheck_radius(radius,*,sandbox=False):
    name='MARKETCHECK_SANDBOX_MAX_RADIUS' if sandbox else 'MARKETCHECK_MAX_RADIUS'
    default=1000 if sandbox else 100
    limit=int(os.getenv(name,str(default)))
    if not 1<=limit<=1000: raise RuntimeError('MarketCheck radius limit must be between 1 and 1000 miles')
    return min(radius,limit)

def provider_error(exc):
    # Do not forward response bodies, request URLs or exception strings:
    # API credentials may be present in any of them.
    if isinstance(exc,httpx.HTTPStatusError):
        code=exc.response.status_code
        messages={400:'Invalid search parameters',401:'Authentication failed; check the API key',403:'Access denied; check endpoint permissions and subscription',422:'Search parameters rejected; check radius, filters and pagination limits',429:'Provider rate limit or quota reached'}
        return f'HTTP {code}: '+messages.get(code,'Provider temporarily unavailable' if code>=500 else 'Provider request failed')
    if isinstance(exc,httpx.TimeoutException): return 'Provider request timed out'
    if isinstance(exc,httpx.RequestError): return 'Provider connection failed'
    if isinstance(exc,RuntimeError) and str(exc) in ('Monthly provider request budget reached','MarketCheck key does not match the selected environment','MarketCheck radius limit must be between 1 and 1000 miles'): return str(exc)
    return 'Provider error: '+type(exc).__name__


def safe_url(value):
    if not isinstance(value,str): return ''
    value=value.strip()
    if value.startswith('//'): value='https:'+value
    try:
        parts=urlsplit(value)
        if parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password or any(c.isspace() for c in value) or '\\' in value: return ''
    except ValueError: return ''
    return value


def normalize(row):
    v, r = row.get('vehicle') or {}, row.get('retailListing') or {}
    d = r.get('dealer') or row.get('dealer') or {}
    if not isinstance(d, dict): d = {'name': str(d)}
    vin = str(v.get('vin') or row.get('vin') or '').upper()
    if len(vin) != 17: return None
    try:
        price, miles, year = int(r['price']), int(r['miles']), int(v['year'])
    except (KeyError, TypeError, ValueError): return None
    url = next((u for key in ('vdp','vdpUrl','vdp_url','url','listingUrl','listing_url') for obj in (r,row) if (u:=safe_url(obj.get(key)))), '')
    return dict(vin=vin, make=v.get('make',''), model=v.get('model',''), trim=v.get('trim',''), year=year, price=price, miles=miles, dealer=d.get('name') or r.get('dealerName') or '', url=url, links={'Auto.dev':url} if url else {}, source='Auto.dev', transmission=v.get('transmission',''), location=', '.join(str(x) for x in [d.get('city') or r.get('city'),d.get('state') or r.get('state')] if x))


def params(p):
    return {'vehicle.make':p['make'],'vehicle.model':p['model'],'vehicle.year':f"{p['min_year']}-{p['max_year']}",'retailListing.price':f"{max(1,p.get('min_price',0))}-{p['max_price']}",'retailListing.miles':f"0-{p['max_miles']}",'retailListing.used':'true','zip':p['zip'],'distance':p['radius'],'sort':'createdAt.desc','limit':20,'includes':'total', **({'vehicle.trim':p['trim']} if p['trim'] else {}), **({'vehicle.transmission':p['transmission']} if p['transmission'] else {})}


async def fetch_live(p, key, max_pages, charge):
    results=[]; truncated=False
    async with httpx.AsyncClient(timeout=25) as client:
        for page in range(1,max_pages+1):
            charge()
            response=await client.get('https://api.auto.dev/listings',params={**params(p),'page':page},headers={'Authorization':f'Bearer {key}'})
            response.raise_for_status(); body=response.json(); rows=body['data']
            if not isinstance(rows,list): raise ValueError('Unexpected inventory response')
            results.extend(x for row in rows if (x:=normalize(row)))
            more=bool((body.get('links') or {}).get('next')) or (body.get('total') or 0)>page*20
            if not more: break
            truncated=page==max_pages
    return results,truncated


def demo(p, run):
    # Synthetic fixtures only; never mixed with real inventory.
    return [dict(vin=f'DEMO{i:013d}',make=p['make'],model=p['model'],trim=p['trim'],year=p['min_year'],price=max(1,p.get('min_price',0),p['max_price']-2000-i*500-(500 if run>1 else 0)),miles=max(0,p['max_miles']-i*500),dealer='Demo dealership',location='Synthetic example',url='',source='Demo',transmission=p['transmission']) for i in range(1,min(run+1,4))]


def normalize_marketcheck(row):
    b=row.get('build') or {}; d=row.get('dealer') or {}; vin=str(row.get('vin') or '').upper()
    if len(vin)!=17: return None
    try: price,miles,year=int(row['price']),int(row['miles']),int(b['year'])
    except (KeyError,TypeError,ValueError): return None
    url=safe_url(row.get('vdp_url')); label='MarketCheck'
    return dict(vin=vin,make=b.get('make',''),model=b.get('model',''),trim=b.get('trim',''),year=year,price=price,miles=miles,dealer=d.get('name',''),location=', '.join(str(x) for x in (d.get('city'),d.get('state')) if x),url=url,links={label:url} if url else {},source=label,transmission=b.get('transmission',''))

async def fetch_marketcheck(p,key,max_pages,charge,*,sandbox=False):
    expected='mc_test_' if sandbox else 'mc_live_'
    if not key.startswith(expected): raise RuntimeError('MarketCheck key does not match the selected environment')
    host='api.sandbox.marketcheck.com' if sandbox else 'api.marketcheck.com'
    results=[]; size=20; truncated=False
    query=dict(api_key=key,make=p['make'],model=p['model'],year_range=f"{p['min_year']}-{p['max_year']}",price_range=f"{max(1,p.get('min_price',0))}-{p['max_price']}",miles_range=f"0-{p['max_miles']}",zip=p['zip'],radius=marketcheck_radius(p['radius'],sandbox=sandbox),car_type='used',rows=size)
    for field in ('trim','transmission'):
        if p.get(field): query[field]=p[field]
    async with httpx.AsyncClient(timeout=25) as client:
        for page in range(max_pages):
            charge()
            response=await client.get(f'https://{host}/v2/search/car/active',params={**query,'start':page*size})
            response.raise_for_status()
            body=response.json(); rows=body['listings']
            if not isinstance(rows,list): raise ValueError('Unexpected MarketCheck response')
            for row in rows:
                v=normalize_marketcheck(row)
                if v:
                    if sandbox:
                        v.update(source='MarketCheck Sandbox',url='',links={})
                    results.append(v)
            more=(body.get('num_found') or 0)>(page+1)*size
            if not more: break
            truncated=page==max_pages-1
    return results,truncated
