import os, sqlite3, time, uuid, secrets, json, random, math, asyncio, logging, hmac, hashlib
from pathlib import Path
from contextlib import asynccontextmanager, contextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import zstandard as zstd

DATA=Path(os.getenv('DATA_DIR','/data')); DATA.mkdir(parents=True,exist_ok=True)
LOGS=Path(os.getenv('LOG_DIR','/logs')); LOGS.mkdir(parents=True,exist_ok=True)
SECRET=os.getenv('CAPTCHA_SECRET',''); EMAIL=os.getenv('CONTACT_EMAIL','')
ORIGINS=set(os.getenv('ALLOWED_ORIGINS','').split(',')); TIMEOUT=int(os.getenv('ATTEMPT_TIMEOUT','180'))
if len(SECRET)<24 or SECRET.startswith('replace-'): raise RuntimeError('Set CAPTCHA_SECRET to a random secret of at least 24 characters')
logging.basicConfig(level=logging.INFO,format='%(message)s',handlers=[logging.StreamHandler(),logging.FileHandler(LOGS/'captcha.log')]); log=logging.getLogger('captcha')
@contextmanager
def db():
    c=sqlite3.connect(DATA/'captcha.sqlite3',timeout=15); c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON'); c.execute('BEGIN IMMEDIATE')
    try: yield c; c.commit()
    except: c.rollback(); raise
    finally: c.close()
c=sqlite3.connect(DATA/'captcha.sqlite3'); c.executescript('''PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, created REAL, consent INTEGER, origin TEXT, completed REAL, revealed REAL, token_hash TEXT, redeemed REAL);
CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, session_id TEXT REFERENCES sessions(id), challenge TEXT, version INTEGER, seed TEXT, config TEXT, answer TEXT, started REAL, ended REAL, outcome TEXT, mouse INTEGER DEFAULT 0, keyboard INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS recordings(session_id TEXT REFERENCES sessions(id), stream TEXT, path TEXT UNIQUE, event_count INTEGER DEFAULT 0, size_bytes INTEGER DEFAULT 0, PRIMARY KEY(session_id,stream));
CREATE INDEX IF NOT EXISTS attempts_session ON attempts(session_id);
CREATE INDEX IF NOT EXISTS attempts_open ON attempts(ended,started);
'''); c.close()
POOL=['canvas-captcha','wall-secret-word','long-link-maze','drag-square-to-circle','draw-circle','rotated-transform-click','wrapped-word-click','tooltip-secret','css-transform-text']
def make(kind,seed):
    r=random.Random(seed); word=lambda: ''.join(r.choices('abcdefghjkmnpqrstuvwxyz',k=7))
    if kind in ('canvas-captcha','tooltip-secret','css-transform-text'): a=word(); return {'word':a},a
    if kind=='wall-secret-word':
        a=word(); words=[word() for _ in range(300)]; i=r.randrange(20,280); words[i:i+2]=['ANCHOR',a]; return {'words':words},a
    if kind in ('long-link-maze','wrapped-word-click','rotated-transform-click'):
        a=word(); items=[word() for _ in range(24)]; items[r.randrange(24)]=a; return {'items':items,'target':a},a
    if kind=='drag-square-to-circle':
        a=[r.randint(120,270),r.randint(45,135)]; return {'target':a},a
    return {},None

def finish(c,a,outcome):
    now=time.time(); c.execute('UPDATE attempts SET ended=?,outcome=? WHERE id=? AND ended IS NULL',(now,outcome,a['id']))
    log.info('%s %-23s %6.1fs  %5d mouse  %4d keys  %s',{'solved':'✓','skipped':'↪','abandoned':'✗','timeout':'✗'}[outcome],a['challenge'],now-a['started'],a['mouse'],a['keyboard'],outcome)
def expire(c):
    for a in c.execute('SELECT * FROM attempts WHERE ended IS NULL AND started<?',(time.time()-TIMEOUT,)).fetchall(): finish(c,a,'timeout')
@asynccontextmanager
async def lifespan(app):
    async def sweep():
        while True:
            with db() as c: expire(c)
            await asyncio.sleep(5)
    task=asyncio.create_task(sweep()); log.info('Starting captcha service on http://127.0.0.1:5788 ❯❯❯❯'); yield; task.cancel()
app=FastAPI(lifespan=lifespan)
def session(c,s):
    row=c.execute('SELECT * FROM sessions WHERE id=?',(s,)).fetchone()
    if not row or time.time()-row['created']>3600: raise HTTPException(404,'Session expired')
    return row
def count(c,s): return c.execute("SELECT count(DISTINCT challenge) FROM attempts WHERE session_id=? AND outcome='solved'",(s,)).fetchone()[0]
def issue(c,s):
    n=count(c,s)
    if n>=3: return {'solved':n}
    rows=c.execute('SELECT * FROM attempts WHERE session_id=? ORDER BY started DESC',(s,)).fetchall()
    for a in rows:
        if a['ended'] is None: return {'id':a['id'],'kind':a['challenge'],'config':json.loads(a['config']),'solved':n}
    done={a['challenge'] for a in rows if a['outcome']=='solved'}; seen={a['challenge'] for a in rows}; choices=[x for x in POOL if x not in seen] or [x for x in POOL if x not in done and (not rows or x!=rows[0]['challenge'])]
    kind=secrets.choice(choices); seed=secrets.token_hex(16); config,answer=make(kind,seed); aid=uuid.uuid4().hex
    c.execute('INSERT INTO attempts(id,session_id,challenge,version,seed,config,answer,started) VALUES(?,?,?,?,?,?,?,?)',(aid,s,kind,1,seed,json.dumps(config),json.dumps(answer),time.time()))
    return {'id':aid,'kind':kind,'config':config,'solved':n}
@app.post('/api/session')
def start(p:dict):
    origin=p.get('origin','');
    if origin and origin not in ORIGINS: raise HTTPException(403)
    s=secrets.token_urlsafe(24)
    with db() as c:
        c.execute('INSERT INTO sessions(id,created,consent,origin) VALUES(?,?,?,?)',(s,time.time(),bool(p.get('consent')),origin)); return {'session':s,**issue(c,s)}
def valid(a,v):
    answer=json.loads(a['answer']); kind=a['challenge']
    if kind=='drag-square-to-circle':
        return isinstance(v,list) and len(v)==2 and all(isinstance(x,(int,float)) for x in v) and math.dist(v,answer)<24
    if kind=='draw-circle':
        if not isinstance(v,list) or not 24<=len(v)<=500: return False
        if not all(isinstance(p,list) and len(p)==2 and all(isinstance(x,(int,float)) and math.isfinite(x) for x in p) for p in v): return False
        cx=sum(p[0] for p in v)/len(v); cy=sum(p[1] for p in v)/len(v); radii=[math.hypot(x-cx,y-cy) for x,y in v]; r=sum(radii)/len(radii)
        angles={int((math.atan2(y-cy,x-cx)+math.pi)/(2*math.pi)*12)%12 for x,y in v}
        return r>20 and len(angles)>=10 and sum(abs(x-r) for x in radii)/len(radii)<r*.4 and math.dist(v[0],v[-1])<r
    return isinstance(v,str) and hmac.compare_digest(v.strip().lower(),answer)
@app.post('/api/attempt')
def attempt(p:dict):
    s=p.get('session'); action=p.get('action');
    with db() as c:
        session(c,s); expire(c); a=c.execute('SELECT * FROM attempts WHERE id=? AND session_id=?',(p.get('id'),s)).fetchone()
        if not a or a['ended'] is not None: return {'ok':True} if action=='abandon' else issue(c,s)
        c.execute('UPDATE attempts SET mouse=max(mouse,?),keyboard=max(keyboard,?) WHERE id=?',(max(0,min(1000000,int(p.get('mouse',0)))),max(0,min(1000000,int(p.get('keyboard',0)))),a['id'])); a=c.execute('SELECT * FROM attempts WHERE id=?',(a['id'],)).fetchone()
        if action=='stats': return {'ok':True}
        if action=='abandon': finish(c,a,'abandoned'); return {'ok':True}
        if action=='skip': finish(c,a,'skipped')
        elif action=='solve':
            if not valid(a,p.get('answer')): return {'retry':True}
            finish(c,a,'solved')
        else: raise HTTPException(400)
        if count(c,s)>=3: c.execute('UPDATE sessions SET completed=coalesce(completed,?) WHERE id=?',(time.time(),s))
        return issue(c,s)
@app.post('/api/events')
async def events(request:Request):
    body=await request.body()
    if len(body)>2_000_000: raise HTTPException(413)
    p=json.loads(body); s=p.get('session'); stream=p.get('stream'); items=p.get('events')
    if stream not in ('rrweb','pointer','events') or not isinstance(items,list): raise HTTPException(400)
    with db() as c:
        row=session(c,s)
        if not row['consent'] or row['revealed']: raise HTTPException(403)
        path=Path('recordings')/s/(stream+'.jsonl.zst'); full=DATA/path; full.parent.mkdir(parents=True,exist_ok=True)
        payload=zstd.ZstdCompressor(level=3).compress(b''.join(json.dumps(e,separators=(',',':')).encode()+b'\n' for e in items))
        with full.open('ab') as f: f.write(payload)
        c.execute('INSERT INTO recordings VALUES(?,?,?,?,?) ON CONFLICT(session_id,stream) DO UPDATE SET event_count=event_count+excluded.event_count,size_bytes=size_bytes+excluded.size_bytes',(s,stream,str(path),len(items),len(payload)))
    return {'ok':True}
@app.post('/api/reveal')
def reveal(p:dict):
    with db() as c:
        s=p.get('session'); row=session(c,s)
        if count(c,s)<3: raise HTTPException(403)
        if row['revealed']: raise HTTPException(409,'Already revealed')
        token=secrets.token_urlsafe(32); digest=hashlib.sha256(token.encode()).hexdigest(); c.execute('UPDATE sessions SET revealed=?,token_hash=? WHERE id=?',(time.time(),digest,s))
        return {'token':token} if row['origin'] else {'email':EMAIL}
@app.post('/api/siteverify')
def verify(p:dict):
    if not hmac.compare_digest(str(p.get('secret','')),SECRET): raise HTTPException(403)
    digest=hashlib.sha256(str(p.get('response','')).encode()).hexdigest()
    with db() as c:
        row=c.execute('SELECT * FROM sessions WHERE token_hash=? AND redeemed IS NULL AND revealed>? AND origin=?',(digest,time.time()-300,p.get('origin',''))).fetchone()
        if not row: return {'success':False}
        c.execute('UPDATE sessions SET redeemed=? WHERE id=?',(time.time(),row['id'])); return {'success':True}
@app.get('/')
def home(): return FileResponse('static/index.html')
app.mount('/static',StaticFiles(directory='static'),name='static')
if __name__=='__main__':
    import uvicorn
    uvicorn.run(app,host='0.0.0.0',port=5788,access_log=False)
