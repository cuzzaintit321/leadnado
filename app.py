import os, secrets, hashlib, hmac, json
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
def db(): return psycopg.connect(DB,row_factory=dict_row)
@asynccontextmanager
async def lifespan(app):
 with db() as c:
  c.execute('CREATE TABLE IF NOT EXISTS sites (id text PRIMARY KEY, domain text UNIQUE NOT NULL)')
  c.execute('CREATE TABLE IF NOT EXISTS events (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, site text REFERENCES sites(id) ON DELETE CASCADE, visitor text NOT NULL, path text NOT NULL, created timestamptz DEFAULT now())')
  c.execute('CREATE INDEX IF NOT EXISTS events_site_time ON events(site,created)')
 yield
app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
security=HTTPBasic()
def auth(a:HTTPBasicCredentials=Depends(security)):
 if not (hmac.compare_digest(a.username.encode(),USER.encode()) and hmac.compare_digest(a.password.encode(),PASSWORD.encode())): raise HTTPException(401,headers={'WWW-Authenticate':'Basic'})
@app.get('/',response_class=HTMLResponse,dependencies=[Depends(auth)])
def home(): return open('static/index.html').read()
class Site(BaseModel):
 domain:str=Field(max_length=253)
@app.post('/api/sites',dependencies=[Depends(auth)])
def add(s:Site):
 domain=s.domain.strip().lower()
 if not domain or any(x in domain for x in '/:@ ?#'): raise HTTPException(400,'Enter a hostname only')
 with db() as c:
  return c.execute('INSERT INTO sites VALUES (%s,%s) ON CONFLICT(domain) DO UPDATE SET domain=excluded.domain RETURNING *',(secrets.token_urlsafe(24),domain)).fetchone()
@app.get('/api/sites',dependencies=[Depends(auth)])
def sites():
 with db() as c:return c.execute('SELECT * FROM sites ORDER BY domain').fetchall()
@app.get('/api/stats/{site}',dependencies=[Depends(auth)])
def stats(site:str):
 with db() as c:
  c.execute("DELETE FROM events WHERE created < now() - interval '30 days'")
  totals=c.execute("SELECT count(*) AS views,count(DISTINCT visitor) AS visitors FROM events WHERE site=%s AND created > now()-interval '7 days'",(site,)).fetchone()
  recent=c.execute("SELECT path,created,visitor FROM events WHERE site=%s ORDER BY created DESC LIMIT 50",(site,)).fetchall()
  leads=c.execute("SELECT visitor,count(*) AS views,least(100,count(*)*5+count(*) FILTER (WHERE path LIKE '%%pricing%%')*20) AS score FROM events WHERE site=%s AND created > now()-interval '7 days' GROUP BY visitor ORDER BY score DESC LIMIT 20",(site,)).fetchall()
 return dict(totals=totals,recent=recent,leads=leads)
@app.delete('/api/sites/{site}',dependencies=[Depends(auth)])
def delete(site:str):
 with db() as c:c.execute('DELETE FROM sites WHERE id=%s',(site,))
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
 with db() as c:
  s=c.execute('SELECT domain FROM sites WHERE id=%s',(site,)).fetchone()
  if not s or host!=s['domain']:return Response(status_code=403)
  c.execute('INSERT INTO events(site,visitor,path) VALUES (%s,%s,%s)',(site,hashlib.sha256((site+visitor).encode()).hexdigest()[:16],path.split('?')[0].split('#')[0]))
 return Response(status_code=204,headers={'Access-Control-Allow-Origin':origin})
app.mount('/static',StaticFiles(directory='static'),name='static')
