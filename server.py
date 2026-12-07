import asyncio, json, math, os, random, re, secrets, time
from pathlib import Path
from aiohttp import web, WSMsgType
BASE=Path(__file__).parent
M=json.loads((BASE/'map.json').read_text()); W,H,S=M['W'],M['H'],M['S']; G=M['guns']; GRID=M['grid']; CR=M['crates']; SPAWN=M['spawns']; ROOMS={}

def num(v,lo,hi,default=0):
    if isinstance(v,(int,float)) and math.isfinite(v): return max(lo,min(hi,v))
    return default

def blocked(x,z,r=.34):
    for dx,dz in [(-r,-r),(r,-r),(-r,r),(r,r),(0,0)]:
        i,j=math.floor((x+dx)/S),math.floor((z+dz)/S)
        if not (0<=i<W and 0<=j<H and GRID[j][i]): return True
    return any(abs(x-c['x'])<c['w']/2+r and abs(z-c['z'])<c['d']/2+r for c in CR)

def move(p,dx,dz):
    if not blocked(p['x']+dx,p['z']): p['x']+=dx
    if not blocked(p['x'],p['z']+dz): p['z']+=dz

def sphere(o,d,c,r):
    v=[c[i]-o[i] for i in range(3)]; t=sum(v[i]*d[i] for i in range(3)); q=sum(x*x for x in v)-t*t
    return t-math.sqrt(max(0,r*r-q)) if t>=0 and q<=r*r else math.inf

def wall(o,d):
    for i in range(1,608):
        t=i*.14; x,y,z=[o[k]+d[k]*t for k in range(3)]; a,b=math.floor(x/S),math.floor(z/S)
        if y<0 or (y<5.4 and not (0<=a<W and 0<=b<H and GRID[b][a])) or any(0<y<c['h'] and abs(x-c['x'])<c['w']/2 and abs(z-c['z'])<c['d']/2 for c in CR): return t
    return 85

def reset_player(p):
    x,z=SPAWN[p['team']][p['slot']]; p.update(x=x*S,z=z*S,y=0,vy=0,a=math.pi if p['team']==0 else 0,pitch=0,hp=100,alive=True,bank=[{'mag':g['mag'],'res':g['res']} for g in G],reload=0,cd=0,flash=0,inp={},tap=False,jump=False,stamp=0)

def shoot(r,p):
    g=G[p['gun']]; b=p['bank'][p['gun']]
    if p['cd']>0 or p['reload']>0 or not b['mag']: return
    p['cd']=g['rate']; b['mag']-=1; p['flash']=.09; p['shots']+=1
    sp=g['spread']*(.25 if p['inp'].get('aim') else 1); a=p['a']+(random.random()-.5)*sp; pitch=p['pitch']+(random.random()-.5)*sp
    o=(p['x'],1.64+p['y'],p['z']); d=(math.sin(a)*math.cos(pitch),math.sin(pitch),-math.cos(a)*math.cos(pitch)); best=wall(o,d); target=None; head=False
    for e in r['players'].values():
        if e is p or not e['alive']: continue
        h=sphere(o,d,(e['x'],1.66+e['y'],e['z']),.24); bdy=sphere(o,d,(e['x'],1.12+e['y'],e['z']),.43); leg=sphere(o,d,(e['x'],.55+e['y'],e['z']),.34); t=min(h,bdy,leg)
        if t<best: best=t; target=e; head=t==h
    if target and target['team']!=p['team']:
        target['hp']=max(0,target['hp']-round(g['damage']*(2.45 if head else 1))); p['hits']+=1
        if target['hp']==0:
            target['alive']=False; target['deaths']+=1; p['kills']+=1; r['feed'].append({'txt':p['name']+'  ▸  '+target['name'],'until':time.monotonic()+4.5})

def start_round(r):
    r['phase']='live'; r['time']=120.; r['serial']+=1; r['feed']=[]
    for p in r['players'].values(): reset_player(p)

def advance(r,dt):
    ps=list(r['players'].values()); both=all(any(p['team']==t for p in ps) for t in (0,1))
    if not both:
        if r['phase']!='waiting': r['phase']='waiting'; r['time']=120.; r['winner']=None
        return
    if r['phase']=='waiting': start_round(r)
    if r['phase']=='end':
        r['delay']-=dt
        if r['delay']<=0: r['round']+=1; start_round(r)
        return
    r['time']=max(0,r['time']-dt)
    for p in ps:
        p['cd']=max(0,p['cd']-dt); p['flash']=max(0,p['flash']-dt)
        if not p['alive']: continue
        i=p['inp'] if time.monotonic()-p['stamp']<.45 else {}; x=num(i.get('x'),-1,1); z=num(i.get('z'),-1,1); length=max(1,math.hypot(x,z)); x/=length; z/=length; a=p['a']; speed=2.55 if i.get('aim') else 4.5
        move(p,(math.cos(a)*x+math.sin(a)*z)*dt*speed,(math.sin(a)*x-math.cos(a)*z)*dt*speed)
        if p['jump'] and p['y']<=.01: p['vy']=4.5
        p['jump']=False; p['y']+=p['vy']*dt; p['vy']-=13*dt
        if p['y']<0: p['y']=p['vy']=0
        if p['reload']>0:
            p['reload']=max(0,p['reload']-dt)
            if not p['reload']:
                b=p['bank'][p['gun']]; n=min(G[p['gun']]['mag']-b['mag'],b['res']); b['mag']+=n; b['res']-=n
        if p['tap'] or (i.get('fire') and G[p['gun']]['auto']): shoot(r,p)
        p['tap']=False
    count=[sum(p['alive'] and p['team']==t for p in ps) for t in (0,1)]
    if not all(count) or r['time']<=0:
        winner=0 if count[0]>=count[1] else 1; r['score'][winner]+=1; r.update(phase='end',winner=winner,delay=3.5)

PUBLIC=('id','name','team','x','z','y','a','pitch','hp','alive','gun','flash','kills','deaths','shots')
async def broadcast(r):
    ps=list(r['players'].values()); common=dict(type='state',code=r['code'],phase=r['phase'],time=r['time'],score=r['score'],round=r['round'],serial=r['serial'],winner=r['winner'],players=[{k:p[k] for k in PUBLIC} for p in ps],feed=[{'txt':f['txt'],'t':4.5} for f in r['feed'] if f['until']>time.monotonic()][-4:][::-1]); r['feed']=[f for f in r['feed'] if f['until']>time.monotonic()]
    async def send(p):
        try: await asyncio.wait_for(p['ws'].send_json(dict(common,you=p['id'],bank=p['bank'],reload=p['reload'],hits=p['hits'],ack=p['ack'])),.25)
        except (ConnectionError,asyncio.TimeoutError,RuntimeError): pass
    await asyncio.gather(*(send(p) for p in ps))

async def simulation(app):
    async def run():
        last=time.monotonic(); tick=0
        while True:
            await asyncio.sleep(.025); n=time.monotonic(); dt=min(.08,n-last); last=n; tick+=1
            for r in list(ROOMS.values()): advance(r,dt)
            if tick%2==0: await asyncio.gather(*(broadcast(r) for r in list(ROOMS.values())))
    task=asyncio.create_task(run()); yield; task.cancel()
    try: await task
    except asyncio.CancelledError: pass

async def socket(request):
    ws=web.WebSocketResponse(heartbeat=15,max_msg_size=4096); await ws.prepare(request); p=r=None; window=time.monotonic(); count=0
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            n=time.monotonic()
            if n-window>1: window=n; count=0
            count+=1
            if count>90: continue
            try: m=json.loads(msg.data)
            except (ValueError,TypeError): continue
            if not isinstance(m,dict): continue
            kind=m.get('type')
            if p is None and kind in ('create','join'):
                code=str(m.get('code','')).upper().strip()
                if kind=='create':
                    if len(ROOMS)>=100: await ws.send_json({'type':'error','message':'Сервер заполнен'}); continue
                    while True:
                        code=secrets.token_hex(3).upper()
                        if code not in ROOMS: break
                    ROOMS[code]=dict(code=code,players={},phase='waiting',time=120.,score=[0,0],round=1,serial=0,winner=None,feed=[])
                r=ROOMS.get(code)
                if not r: await ws.send_json({'type':'error','message':'Комната не найдена'}); continue
                t=1 if m.get('team')==1 else 0; slots={q['slot'] for q in r['players'].values() if q['team']==t}
                if len(slots)>=5: await ws.send_json({'type':'error','message':'Команда заполнена. Выбери другую.'}); continue
                name=re.sub(r'[^\w .-]','',str(m.get('name','')),flags=re.UNICODE)[:18].strip() or ('CT' if t==0 else 'T')+'-'+str(len(slots)+1)
                p=dict(id=secrets.token_hex(8),name=name,team=t,slot=next(i for i in range(5) if i not in slots),gun=int(num(m.get('gun'),0,4)),ws=ws,kills=0,deaths=0,shots=0,hits=0,ack=0); reset_player(p)
                if r['phase'] in ('live','end'): p['alive']=False; p['hp']=0
                r['players'][p['id']]=p; await ws.send_json({'type':'joined','code':code,'id':p['id'],'team':t}); continue
            if p is None: continue
            if kind=='change_team':
                t=m.get('team')
                if type(t) is not int or t not in (0,1):
                    await ws.send_json({'type':'team_error','message':'Выбери CT или T.'}); continue
                if t==p['team']:
                    await ws.send_json({'type':'team_changed','team':t,'message':'Ты уже в этой команде.'}); continue
                slots={q['slot'] for q in r['players'].values() if q['team']==t}
                if len(slots)>=5:
                    await ws.send_json({'type':'team_error','message':'Команда заполнена. Выбери другую.'}); continue
                p['team']=t; p['slot']=next(i for i in range(5) if i not in slots); reset_player(p)
                if r['phase'] in ('live','end'):
                    p['alive']=False; p['hp']=0
                    note='Команда изменена. Вступишь в бой в следующем раунде.'
                else:
                    note='Команда изменена. Ожидаем начала матча.'
                await ws.send_json({'type':'team_changed','team':t,'message':note}); continue
            if kind=='input':
                p['inp']={k:m.get(k) for k in ('x','z','aim','fire')}; p['stamp']=n; p['ack']=int(num(m.get('seq'),0,1e9)); p['a']=num(m.get('a'),-math.pi,math.pi,p['a']); p['pitch']=num(m.get('pitch'),-1.25,1.25,p['pitch']); p['tap']|=m.get('tap') is True; p['jump']|=m.get('jump') is True
                g=int(num(m.get('gun'),0,4,p['gun']))
                if g!=p['gun']: p['gun']=g; p['reload']=0; p['cd']=max(p['cd'],.18)
                if m.get('reload') is True and p['alive'] and not p['reload']:
                    b=p['bank'][g]
                    if b['mag']<G[g]['mag'] and b['res']: p['reload']=G[g]['reload']
    finally:
        if p and r:
            r['players'].pop(p['id'],None)
            if not r['players']: ROOMS.pop(r['code'],None)
    return ws

async def index(request): return web.FileResponse(BASE/'index.html', headers={'Cache-Control':'no-cache, must-revalidate'})
app=web.Application(); app.router.add_get('/',index); app.router.add_get('/index.html',index); app.router.add_get('/ws',socket); app.cleanup_ctx.append(simulation)
if __name__=='__main__': web.run_app(app,host='0.0.0.0',port=int(os.environ.get('PORT','8080')))
