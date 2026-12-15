import os, secrets, hashlib, hmac, json, asyncio, re
from starlette.concurrency import run_in_threadpool
from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import psycopg
from psycopg.rows import dict_row
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
DB=os.environ['DATABASE_URL']; PASSWORD=os.environ['ADMIN_PASSWORD']; USER=os.getenv('ADMIN_USER','admin')
def db(): return psycopg.connect(DB,row_factory=dict_row,connect_timeout=5,options='-c statement_timeout=5000')
@asynccontextmanager
async def lifespan(app):
 with db() as c:
  c.execute('CREATE TABLE IF NOT EXISTS sites (id text PRIMARY KEY, domain text UNIQUE NOT NULL)')
  c.execute('CREATE TABLE IF NOT EXISTS events (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, site text REFERENCES sites(id) ON DELETE CASCADE, visitor text NOT NULL, path text NOT NULL, created timestamptz DEFAULT now())')
  c.execute("CREATE TABLE IF NOT EXISTS customers (username text PRIMARY KEY, salt text NOT NULL, password_hash text NOT NULL)")
  c.execute("ALTER TABLE sites ADD COLUMN IF NOT EXISTS owner text NOT NULL DEFAULT 'admin'")
  c.execute('ALTER TABLE sites DROP CONSTRAINT IF EXISTS sites_domain_key')
  c.execute('CREATE UNIQUE INDEX IF NOT EXISTS sites_owner_domain ON sites(owner,domain)')
  c.execute("CREATE TABLE IF NOT EXISTS contacts (id text PRIMARY KEY, owner text NOT NULL, email text NOT NULL, name text NOT NULL, permission_note text NOT NULL, created timestamptz DEFAULT now(), UNIQUE(owner,email))")
  c.execute("CREATE TABLE IF NOT EXISTS campaign_drafts (id text PRIMARY KEY, owner text NOT NULL, subject text NOT NULL, body text NOT NULL, created timestamptz DEFAULT now())")
  c.execute("CREATE TABLE IF NOT EXISTS auth_limits (bucket text PRIMARY KEY, hits integer NOT NULL, expires timestamptz NOT NULL)")
  c.execute("CREATE TABLE IF NOT EXISTS billing_events (id text PRIMARY KEY, event_type text NOT NULL, received timestamptz DEFAULT now())")
  c.execute("CREATE TABLE IF NOT EXISTS billing_checkouts (session_id text PRIMARY KEY, owner text NOT NULL, payment_status text NOT NULL, received timestamptz DEFAULT now())")
  c.execute("CREATE TABLE IF NOT EXISTS subscriptions (id text PRIMARY KEY, owner text NOT NULL, status text NOT NULL, plan text NOT NULL, event_time bigint NOT NULL)")
  c.execute('CREATE INDEX IF NOT EXISTS events_site_time ON events(site,created)')
  c.execute('CREATE TABLE IF NOT EXISTS collection_limits (site text REFERENCES sites(id) ON DELETE CASCADE, minute timestamptz, hits integer NOT NULL, PRIMARY KEY(site,minute))')
 async def cleanup():
  while True:
   try:
    await run_in_threadpool(purge)
   except Exception:
    import logging
    logging.exception('Retention cleanup failed')
   await asyncio.sleep(3600)
 task=asyncio.create_task(cleanup())
 try: yield
 finally:
  task.cancel()
  await asyncio.gather(task,return_exceptions=True)
def purge():
 with db() as c:
  c.execute("DELETE FROM events WHERE created < now() - interval '30 days'")
  c.execute("DELETE FROM auth_limits WHERE expires < now()")
  c.execute("DELETE FROM collection_limits WHERE minute < now() - interval '1 hour'")
app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
@app.middleware('http')
async def headers(request, call_next):
 if (request.method in ("POST","PUT","PATCH","DELETE")
     and request.url.path.startswith("/api/") and request.url.path != "/api/billing/webhook"):
  origin=request.headers.get("origin")
  host=request.headers.get("host","")
  if (request.headers.get("sec-fetch-site") in ("cross-site","same-site")
      or (origin is not None and origin not in ("https://"+host,"http://"+host))):
   return Response("Cross-origin request denied",status_code=403)
 response=await call_next(request)
 response.headers['X-Content-Type-Options']='nosniff'
 response.headers['Referrer-Policy']='no-referrer'
 response.headers['X-Frame-Options']='DENY'
 if not request.url.path.startswith('/static/'):
  response.headers['Cache-Control']='no-store'
 return response
@app.get('/healthz')
def health():
 with db() as c: c.execute('SELECT 1')
 return {'ok':True}
security=HTTPBasic()
def auth(request:Request,a:HTTPBasicCredentials=Depends(security)):
 if a.username==USER and hmac.compare_digest(a.password.encode(),PASSWORD.encode()): return 'admin'
 if len(a.password)>256 or len(a.username)>128: raise HTTPException(401)
 bucket=hashlib.sha256((request.client.host if request.client else 'unknown').encode()).hexdigest()
 with db() as c:
  if c.execute('SELECT 1 FROM auth_limits WHERE bucket=%s AND hits>20 AND expires>now()',(bucket,)).fetchone(): raise HTTPException(429,'Too many failed attempts')
 with db() as c:
  row=c.execute('SELECT salt,password_hash FROM customers WHERE username=%s',(a.username,)).fetchone()
 if row and hmac.compare_digest(hashlib.scrypt(a.password.encode(),salt=bytes.fromhex(row['salt']),n=16384,r=8,p=1).hex(),row['password_hash']): return 'customer:'+a.username
 bucket=hashlib.sha256((request.client.host if request.client else 'unknown').encode()).hexdigest()
 with db() as c:
  attempt=c.execute("INSERT INTO auth_limits VALUES (%s,1,now()+interval '5 minutes') ON CONFLICT(bucket) DO UPDATE SET hits=CASE WHEN auth_limits.expires<now() THEN 1 ELSE auth_limits.hits+1 END, expires=CASE WHEN auth_limits.expires<now() THEN excluded.expires ELSE auth_limits.expires END RETURNING hits",(bucket,)).fetchone()
 if attempt['hits']>20: raise HTTPException(429,'Too many failed attempts')
 raise HTTPException(401,headers={'WWW-Authenticate':'Basic'})
class Customer(BaseModel):
 username:str=Field(min_length=3,max_length=128,pattern=r'^[a-zA-Z0-9_.@-]+$'
)
 password:str=Field(min_length=16,max_length=256)
@app.post('/api/admin/customers',status_code=201)
def provision(customer:Customer,owner:str=Depends(auth)):
 if owner!='admin': raise HTTPException(403)
 if customer.username==USER: raise HTTPException(409)
 salt=secrets.token_hex(16)
 digest=hashlib.scrypt(customer.password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
 with db() as c:
  row=c.execute('INSERT INTO customers VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING username',(customer.username,salt,digest)).fetchone()
 if not row: raise HTTPException(409)
 return row
def site_limit(c,owner):
 if owner=='admin': return 1000
 rows=c.execute("SELECT plan FROM subscriptions WHERE owner=%s AND status IN ('active','trialing')",(owner,)).fetchall()
 limits={'pro':10,'business':50,'agency':200}
 if os.getenv('ENABLE_TEST_ENTITLEMENTS')!='1': return 2
 return max([2]+[limits.get(row['plan'],2) for row in rows])
def require_site(c,site,owner):
 if not c.execute('SELECT id FROM sites WHERE id=%s AND owner=%s',(site,owner)).fetchone(): raise HTTPException(404)
@app.get('/welcome',response_class=HTMLResponse)
def welcome(): return open('static/landing.html').read()
@app.get('/',response_class=HTMLResponse,dependencies=[Depends(auth)])
def home(): return open('static/index.html').read()
class Site(BaseModel):
 domain:str=Field(max_length=253)
@app.post('/api/sites',dependencies=[Depends(auth)])
def add(s:Site,owner:str=Depends(auth)):
 domain=s.domain.strip().lower()
 if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?',domain) or '..' in domain: raise HTTPException(400,'Enter a hostname only')
 with db() as c:
  c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(owner,))
  existing=c.execute('SELECT id FROM sites WHERE owner=%s AND domain=%s',(owner,domain)).fetchone()
  if not existing and c.execute('SELECT count(*) AS n FROM sites WHERE owner=%s',(owner,)).fetchone()['n']>=site_limit(c,owner): raise HTTPException(409,'Website plan limit reached')
  return c.execute('INSERT INTO sites(id,domain,owner) VALUES (%s,%s,%s) ON CONFLICT(owner,domain) DO UPDATE SET domain=excluded.domain RETURNING id,domain',(secrets.token_urlsafe(24),domain,owner)).fetchone()
@app.get('/api/sites',dependencies=[Depends(auth)])
def sites(owner:str=Depends(auth)):
 with db() as c:return c.execute('SELECT id,domain FROM sites WHERE owner=%s ORDER BY domain',(owner,)).fetchall()
@app.get('/api/stats/{site}',dependencies=[Depends(auth)])
def stats(site:str,owner:str=Depends(auth)):
 with db() as c:
  require_site(c,site,owner)
  totals=c.execute("SELECT count(*) AS views,count(DISTINCT visitor) AS visitors FROM events WHERE site=%s AND created > now()-interval '7 days'",(site,)).fetchone()
  recent=c.execute("SELECT path,created,visitor FROM events WHERE site=%s ORDER BY created DESC LIMIT 50",(site,)).fetchall()
  leads=c.execute("SELECT visitor,count(*) AS views,least(100,count(*)*5+count(*) FILTER (WHERE path LIKE '%%pricing%%')*20) AS score FROM events WHERE site=%s AND created > now()-interval '7 days' GROUP BY visitor ORDER BY score DESC LIMIT 20",(site,)).fetchall()
 return dict(totals=totals,recent=recent,leads=leads)
@app.delete('/api/sites/{site}',dependencies=[Depends(auth)])
def delete(site:str,owner:str=Depends(auth)):
 with db() as c:
  require_site(c,site,owner)
  c.execute('DELETE FROM sites WHERE id=%s AND owner=%s',(site,owner))
 return {'ok':True}
@app.post('/collect/{site}')
async def collect(site:str,r:Request):
 origin=r.headers.get('origin','')
 try: host=urlsplit(origin).hostname
 except ValueError:return Response(status_code=400)
 if r.headers.get('sec-gpc')=='1' or r.headers.get('dnt')=='1':return Response(status_code=204)
 body=bytearray()
 async for chunk in r.stream():
  body.extend(chunk)
  if len(body)>2048:return Response(status_code=413)
 try:
  data=json.loads(body); visitor=data['visitor']; path=data['path']
  if not isinstance(visitor,str) or len(visitor)>64 or not isinstance(path,str) or not path.startswith('/') or len(path)>512:return Response(status_code=400)
 except (ValueError,KeyError,TypeError):return Response(status_code=400)
 return await run_in_threadpool(store_event,site,host,origin,visitor,path)
def store_event(site,host,origin,visitor,path):
 with db() as c:
  s=c.execute('SELECT domain FROM sites WHERE id=%s',(site,)).fetchone()
  if not s or host!=s['domain']:return Response(status_code=403)
  limit=c.execute("INSERT INTO collection_limits VALUES (%s,date_trunc('minute',now()),1) ON CONFLICT(site,minute) DO UPDATE SET hits=collection_limits.hits+1 WHERE collection_limits.hits<600 RETURNING hits",(site,)).fetchone()
  if not limit:return Response(status_code=429)
  c.execute('INSERT INTO events(site,visitor,path) VALUES (%s,%s,%s)',(site,hashlib.sha256((site+visitor).encode()).hexdigest()[:16],path.split('?')[0].split('#')[0]))
 return Response(status_code=204,headers={'Access-Control-Allow-Origin':origin})
class Contact(BaseModel):
 email:str=Field(min_length=3,max_length=254)
 name:str=Field(max_length=200)
 permission_note:str=Field(min_length=5,max_length=1000)
@app.post('/api/contacts',status_code=201)
def add_contact(contact:Contact,owner:str=Depends(auth)):
 email=contact.email.strip().lower()
 if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',email): raise HTTPException(400,'Invalid email')
 with db() as c:
  row=c.execute('INSERT INTO contacts(id,owner,email,name,permission_note) VALUES (%s,%s,%s,%s,%s) ON CONFLICT(owner,email) DO NOTHING RETURNING id,email,name,permission_note',(secrets.token_urlsafe(24),owner,email,contact.name,contact.permission_note)).fetchone()
 if not row: raise HTTPException(409)
 return row
@app.get('/api/contacts')
def contacts(owner:str=Depends(auth)):
 with db() as c: return c.execute('SELECT id,email,name,permission_note,created FROM contacts WHERE owner=%s ORDER BY created DESC LIMIT 1000',(owner,)).fetchall()
@app.delete('/api/contacts/{contact}')
def delete_contact(contact:str,owner:str=Depends(auth)):
 with db() as c:
  if not c.execute('DELETE FROM contacts WHERE id=%s AND owner=%s RETURNING id',(contact,owner)).fetchone(): raise HTTPException(404)
 return {'ok':True}
class Draft(BaseModel):
 subject:str=Field(min_length=1,max_length=200)
 body:str=Field(min_length=1,max_length=20000)
@app.post('/api/campaigns',status_code=201)
def create_draft(draft:Draft,owner:str=Depends(auth)):
 with db() as c:
  return c.execute('INSERT INTO campaign_drafts(id,owner,subject,body) VALUES (%s,%s,%s,%s) RETURNING id,subject,body,created',(secrets.token_urlsafe(24),owner,draft.subject,draft.body)).fetchone()
@app.get('/api/campaigns')
def list_drafts(owner:str=Depends(auth)):
 with db() as c:
  return c.execute('SELECT id,subject,body,created FROM campaign_drafts WHERE owner=%s ORDER BY created DESC LIMIT 100',(owner,)).fetchall()
@app.delete('/api/campaigns/{draft}')
def delete_draft(draft:str,owner:str=Depends(auth)):
 with db() as c:
  if not c.execute('DELETE FROM campaign_drafts WHERE id=%s AND owner=%s RETURNING id',(draft,owner)).fetchone(): raise HTTPException(404)
 return {'ok':True}
@app.get('/api/integrations')
def integrations(owner:str=Depends(auth)):
 return {'ai_configured':bool(os.getenv('OPENAI_API_KEY') and os.getenv('OPENAI_MODEL')),'billing_enabled':False,'email_delivery_enabled':False,'enrichment_enabled':False}
class DraftPrompt(BaseModel):
 brief:str=Field(min_length=5,max_length=2000)
@app.post('/api/ai/draft')
def ai_draft(prompt:DraftPrompt,owner:str=Depends(auth)):
 import urllib.request
 key=os.getenv('OPENAI_API_KEY')
 model=os.getenv('OPENAI_MODEL')
 if not key or not model: raise HTTPException(503,'AI integration not configured')
 if owner!='admin': raise HTTPException(403,'AI is restricted to administrator during beta')
 payload={'model':model,'input':prompt.brief,'instructions':'Draft a permission-based marketing email for human review. Do not invent claims or imply a prior relationship. Return subject and body.','max_output_tokens':600,'store':False}
 req=urllib.request.Request('https://api.openai.com/v1/responses',data=json.dumps(payload).encode(),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},method='POST')
 try:
  with urllib.request.urlopen(req,timeout=30) as response: result=json.load(response)
 except Exception: raise HTTPException(502,'AI provider request failed')
 draft='\\n'.join(part.get('text','') for item in result.get('output',[]) for part in item.get('content',[]) if part.get('type')=='output_text')
 if not draft: raise HTTPException(502,'No draft returned')
 return {'draft':draft,'requires_review':True}
@app.get('/api/plans')
def plans():
 return {'billing_enabled':False,'plans':[{'name':'Free','monthly_usd':0},{'name':'Pro','monthly_usd':29},{'name':'Business','monthly_usd':79},{'name':'Agency','monthly_usd':199}],'preview':True}
class CheckoutRequest(BaseModel):
 plan:str
@app.post('/api/billing/checkout')
def checkout(data:CheckoutRequest,owner:str=Depends(auth)):
 import urllib.request
 from urllib.parse import urlencode
 if owner=='admin': raise HTTPException(403,'Customer account required')
 key=os.getenv('STRIPE_SECRET_KEY','')
 base=os.getenv('PUBLIC_BASE_URL','').rstrip('/')
 prices={p:os.getenv('STRIPE_PRICE_'+p.upper(),'') for p in ('pro','business','agency')}
 price=prices.get(data.plan)
 if not key.startswith('sk_test_') or not base.startswith('https://') or not price: raise HTTPException(503,'Test billing not configured')
 fields={'mode':'subscription','line_items[0][price]':price,'line_items[0][quantity]':'1','client_reference_id':owner,'subscription_data[metadata][owner]':owner,'subscription_data[metadata][plan]':data.plan,'success_url':base+'/welcome?checkout=complete','cancel_url':base+'/welcome?checkout=cancelled'}
 req=urllib.request.Request('https://api.stripe.com/v1/checkout/sessions',data=urlencode(fields).encode(),headers={'Authorization':'Bearer '+key},method='POST')
 try:
  with urllib.request.urlopen(req,timeout=15) as response: result=json.load(response)
 except Exception: raise HTTPException(502,'Billing provider unavailable')
 return {'url':result['url'],'test_mode':True}
@app.post('/api/billing/webhook')
async def stripe_webhook(request:Request):
 import time
 secret=os.getenv('STRIPE_WEBHOOK_SECRET','')
 if not secret: raise HTTPException(503,'Webhook not configured')
 raw=bytearray()
 async for chunk in request.stream():
  raw.extend(chunk)
  if len(raw)>262144: raise HTTPException(413)
 try:
  fields=[part.split('=',1) for part in request.headers.get('stripe-signature','').split(',')]
  timestamp=int(next(v for k,v in fields if k=='t'))
  signatures=[v for k,v in fields if k=='v1']
  expected=hmac.new(secret.encode(),str(timestamp).encode()+b'.'+raw,hashlib.sha256).hexdigest()
  if abs(time.time()-timestamp)>300 or not any(hmac.compare_digest(expected,v) for v in signatures): raise ValueError()
  event=json.loads(raw)
  if event.get('livemode') is not False: raise ValueError()
  event_id=event['id']; event_type=event['type']
 except (ValueError,KeyError,TypeError,StopIteration): raise HTTPException(400,'Invalid webhook')
 return await run_in_threadpool(record_billing_event,event_id,event_type,event)
def record_billing_event(event_id,event_type,event):
 with db() as c:
  row=c.execute('INSERT INTO billing_events(id,event_type) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id',(event_id,event_type)).fetchone()
  if row and event_type=='checkout.session.completed':
   obj=event['data']['object']
   owner=obj.get('client_reference_id','')
   if isinstance(owner,str) and owner.startswith('customer:') and c.execute('SELECT 1 FROM customers WHERE username=%s',(owner[9:],)).fetchone():
    c.execute('INSERT INTO billing_checkouts(session_id,owner,payment_status) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING',(obj['id'],owner,obj.get('payment_status','unknown')))
  if row and event_type in ('customer.subscription.created','customer.subscription.updated','customer.subscription.deleted'):
   obj=event['data']['object']
   metadata=obj.get('metadata') or {}
   owner=metadata.get('owner','')
   plan=metadata.get('plan','')
   if isinstance(owner,str) and owner.startswith('customer:') and plan in ('pro','business','agency') and c.execute('SELECT 1 FROM customers WHERE username=%s',(owner[9:],)).fetchone():
    status='canceled' if event_type.endswith('.deleted') else obj.get('status','unknown')
    c.execute("INSERT INTO subscriptions VALUES (%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET status=excluded.status,plan=excluded.plan,event_time=excluded.event_time WHERE subscriptions.owner=excluded.owner AND subscriptions.event_time<excluded.event_time",(obj['id'],owner,status,plan,int(event['created'])))
 return {'received':True}
@app.get('/api/billing/status')
def billing_status(owner:str=Depends(auth)):
 with db() as c:
  rows=c.execute('SELECT session_id,payment_status,received FROM billing_checkouts WHERE owner=%s ORDER BY received DESC LIMIT 10',(owner,)).fetchall()
  subscriptions=c.execute('SELECT id,status,plan FROM subscriptions WHERE owner=%s ORDER BY event_time DESC',(owner,)).fetchall()
 return {'test_mode':True,'checkouts':rows,'subscriptions':subscriptions,'paid_entitlements_enabled':os.getenv('ENABLE_TEST_ENTITLEMENTS')=='1'}
@app.get('/api/contacts/export')
def export_contacts(owner:str=Depends(auth)):
 import csv,io
 with db() as c:
  rows=c.execute('SELECT email,name,permission_note FROM contacts WHERE owner=%s ORDER BY created DESC',(owner,)).fetchall()
 output=io.StringIO()
 writer=csv.writer(output)
 writer.writerow(['email','name','permission_note'])
 for row in rows:
  writer.writerow([("'"+v if v.lstrip().startswith(('=','+','-','@')) or v.startswith(('\t','\r','\n')) else v) for v in (row['email'],row['name'],row['permission_note'])])
 return Response(output.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="leadnado-contacts.csv"'})
app.mount('/static',StaticFiles(directory='static'),name='static')
