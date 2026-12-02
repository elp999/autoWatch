import httpx


def normalize(row):
    v, r = row.get('vehicle') or {}, row.get('retailListing') or {}
    d = r.get('dealer') or row.get('dealer') or {}
    if not isinstance(d, dict): d = {'name': str(d)}
    vin = str(v.get('vin') or row.get('vin') or '').upper()
    if len(vin) != 17: return None
    try:
        price, miles, year = int(r['price']), int(r['miles']), int(v['year'])
    except (KeyError, TypeError, ValueError): return None
    url = r.get('vdp') or r.get('vdpUrl') or r.get('url') or ''
    if not isinstance(url, str) or not url.startswith(('https://','http://')): url = ''
    return dict(vin=vin, make=v.get('make',''), model=v.get('model',''), trim=v.get('trim',''), year=year, price=price, miles=miles, dealer=d.get('name') or r.get('dealerName') or '', url=url, source='Auto.dev', transmission=v.get('transmission',''), location=', '.join(str(x) for x in [d.get('city') or r.get('city'),d.get('state') or r.get('state')] if x))


def params(p):
    return {'vehicle.make':p['make'],'vehicle.model':p['model'],'vehicle.year':f"{p['min_year']}-{p['max_year']}",'retailListing.price':f"1-{p['max_price']}",'retailListing.miles':f"0-{p['max_miles']}",'retailListing.used':'true','zip':p['zip'],'distance':p['radius'],'sort':'createdAt.desc','limit':20,'includes':'total', **({'vehicle.trim':p['trim']} if p['trim'] else {}), **({'vehicle.transmission':p['transmission']} if p['transmission'] else {})}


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
    return [dict(vin=f'DEMO{i:013d}',make=p['make'],model=p['model'],trim=p['trim'],year=p['min_year'],price=max(1,p['max_price']-2000-i*500-(500 if run>1 else 0)),miles=max(0,p['max_miles']-i*500),dealer='Demo dealership',location='Synthetic example',url='',source='Demo',transmission=p['transmission']) for i in range(1,min(run+1,4))]
