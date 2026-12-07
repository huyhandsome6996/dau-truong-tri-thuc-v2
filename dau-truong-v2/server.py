import json, threading, time, secrets, socket, os, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse,parse_qs
ROOT=Path(__file__).resolve().parent
Q=json.loads((ROOT/'questions.json').read_text(encoding='utf-8'))
KEY=os.environ.get('ADMIN_KEY') or secrets.token_urlsafe(18); LOCK=threading.RLock(); DEV={}; LAST=None

def fresh(): return dict(scores=[0]*9,used=[],active=None,phase='lobby',winner=None,excluded=[],deadline=0,rev=0,event='',round=0,feedback=None,locked=False)
S=fresh()
def event(e): S['rev']+=1; S['event']=e

def snapshot(admin=False):
 s=dict(S); s['counts']=[sum(1 for g,t,n in DEV.values() if g==i and time.time()-t<15) for i in range(9)]; s['members']=[[{'id':k,'name':n} for k,(g,t,n) in DEV.items() if g==i and time.time()-t<15] for i in range(9)] if admin else []; s['now']=time.time(); s['canUndo']=LAST is not None
 if S['active'] is not None:
  s['question']=dict(Q[S['active']]);
  if S['phase']!='reveal': s['question'].pop('answer',None)
 return s

def action(d,admin):
 global S,LAST
 a=d.get('action'); now=time.time()
 if a=='join':
  g=int(d['team']); assert 0<=g<9
  if S['locked'] and d['id'] not in DEV: raise PermissionError()
  DEV[d['id']]=(g,now,str(d.get('name',''))[:80] or 'Thành viên'); return
 if a=='buzz':
  g=DEV.get(d.get('id'),(-1,0))[0]
  if g>=0 and S['phase']=='open' and g not in S['excluded'] and d.get('round')==S['round']:
   S.update(phase='answer',winner=g,deadline=0);event('bell')
  return
 if not admin: raise PermissionError()
 if a=='start' and S['phase']=='lobby': S.update(phase='board');event('start')
 elif a=='lock': S['locked']=not S['locked'];event('lock')
 elif a=='remove': DEV.pop(d.get('member'),None);event('remove')
 elif a=='select' and S['phase']=='board':
  n=int(d['n']); assert 0<=n<20 and n not in S['used']; LAST=None
  S.update(active=n,phase='open',winner=None,excluded=[],feedback=None,deadline=0,round=S['round']+1);event('open')
 elif a in ('correct','wrong','choose') and S['phase']=='answer':
  if d.get('round')!=S['round']: return
  q=Q[S['active']]; opts=q['options']; chosen=None
  if a=='choose':
   chosen=int(d['choice']); assert 0<=chosen<len(opts)
   a='correct' if q['answer'].startswith(opts[chosen]) else 'wrong'
  elif opts: return
  LAST=json.loads(json.dumps(S));g=S['winner']; S['scores'][g]+=10 if a=='correct' else -20; S['feedback']={'team':g,'correct':a=='correct','choice':chosen}
  if a=='correct': S.update(phase='reveal',deadline=0);event('correct')
  else:
   S['excluded'].append(g); S.update(phase='open' if len(S['excluded'])<9 else 'reveal',winner=None,deadline=0,round=S['round']+1);event('wrong')
 elif a=='reveal' and S['active'] is not None: S.update(phase='reveal',deadline=0);event('reveal')
 elif a=='next' and S['active'] is not None:
  S['used'].append(S['active']);S.update(active=None,phase='finished' if len(S['used'])==20 else 'board',winner=None,excluded=[],deadline=0);LAST=None;event('finish' if S['phase']=='finished' else 'next')
 elif a=='undo' and LAST:
  r=S['rev'];S=LAST;LAST=None;S['rev']=r;S['deadline']=0;event('undo')
 elif a=='reset':
  r=S['rev'];rd=S['round'];S=fresh();S.update(rev=r,round=rd+1);LAST=None;event('reset')

class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def send(self,body,kind='application/json',status=200):
  if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False).encode()
  self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 def do_GET(self):
  u=urlparse(self.path); p=parse_qs(u.query); admin=p.get('key',[''])[0]==KEY
  if u.path=='/state':
   with LOCK:
    id=p.get('id',[''])[0]
    if id in DEV: DEV[id]=(DEV[id][0],time.time(),DEV[id][2])
    s=snapshot(admin)
   self.send(s)
  elif u.path=='/qr':
   try:
    import qrcode, qrcode.image.svg
    import io
    host=self.headers.get('Host')
    proto='https' if (self.headers.get('X-Forwarded-Proto')=='https' or os.environ.get('RENDER')) else 'http'
    qr_url=f"{os.environ['RENDER_EXTERNAL_URL'].rstrip('/')}/?role=player" if os.environ.get('RENDER_EXTERNAL_URL') else (f'{proto}://{host}/?role=player' if (os.environ.get('RENDER') and host) else PLAYER)
    b=io.BytesIO();qrcode.make(qr_url,image_factory=qrcode.image.svg.SvgPathImage).save(b);self.send(b.getvalue(),'image/svg+xml')
   except Exception: self.send(b'QR unavailable','text/plain',404)
  elif u.path=='/': self.send((ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
  else: self.send({},status=404)
 def do_POST(self):
  try:
   d=json.loads(self.rfile.read(int(self.headers['Content-Length'])));admin=d.get('key')==KEY
   with LOCK: action(d,admin);s=snapshot(admin)
   self.send(s)
  except Exception: self.send({'error':'Yêu cầu không hợp lệ'},status=400)
if __name__=='__main__':
 sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
 try: sock.connect(('8.8.8.8',80));ip=sock.getsockname()[0]
 except OSError: ip=socket.gethostbyname(socket.gethostname())
 finally: sock.close()
 PORT=int(os.environ.get('PORT', '8000'))
 ext_url=os.environ.get('RENDER_EXTERNAL_URL','').rstrip('/')
 if ext_url:
  PLAYER=f'{ext_url}/?role=player';HOST=f'{ext_url}/?role=admin&key={KEY}'
 else:
  PLAYER=f'http://{ip}:{PORT}/?role=player';HOST=f'http://localhost:{PORT}/?role=admin&key={KEY}&lan={ip}'
 server=ThreadingHTTPServer(('0.0.0.0',PORT),Handler)
 print('TRANG NGUOI CHOI:',PLAYER,'\nTRANG DIEU KHIEN:',HOST,flush=True)
 if not os.environ.get('NO_BROWSER') and not os.environ.get('RENDER'): webbrowser.open(HOST)
 server.serve_forever()
