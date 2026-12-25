"""Windows 本机版。仅在当前用户运行期间提供回环接口。"""
import os, sys, time, json, threading, secrets, subprocess, hashlib, re, tempfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import date
from contextlib import contextmanager
import wxparse, wxtime

BASE = Path(__file__).resolve().parent
if BASE.drive.upper() == 'C:':
    raise SystemExit('请放在 D 盘运行。')
ROOT = Path('D:/AI/群智管家本机数据')
TEMP = ROOT / '临时'
TEMP.mkdir(exist_ok=True,parents=True)
for key in ('TMPDIR','TEMP','TMP'):
    os.environ[key]=str(TEMP)
tempfile.tempdir=str(TEMP)
sys.dont_write_bytecode=True
sys.path.insert(0, str(Path.home()/'.agents/skills/wechat-chat-exporter/scripts'))
import export_wechat as reader
import wechat_db as db
WEIXIN=Path('D:/聊天/Weixin/Weixin.exe')
STORE=Path('D:/聊天/xwechat_files')
EDGE=Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')
SESSION=secrets.token_urlsafe(32)
LOCK=threading.Lock()
last_seen=time.monotonic()
closing_at=None
class Notice(Exception): pass

def open_wechat():
    if not WEIXIN.is_file():
        raise Notice('没有找到这台电脑的微信客户端，请手动打开微信后点「刷新群列表」。')
    subprocess.Popen([str(WEIXIN)],cwd=WEIXIN.parent,close_fds=True)

def ident(root,room):
    return hashlib.sha256((str(root)+'|'+room).encode()).hexdigest()[:24]

@contextmanager
def contacts():
    # 使用电脑已配置好的导出器，不安装、修改或重新采集凭据。
    try:
        access=reader.load_keystore(reader.resolve_secret(None))
    except Exception:
        raise Notice('本机微信导出工具尚未就绪，请检查本机已有的读取配置。') from None
    roots=[p for p in STORE.glob('*/db_storage') if (p/'contact/contact.db').is_file()
           and reader.verify_database(p/'contact/contact.db',access)]
    if len(roots)!=1:
        raise Notice('无法唯一确认已配置的微信账号，请检查电脑微信和本机导出工具的账号配置。')
    root=roots[0]
    with tempfile.TemporaryDirectory(dir=TEMP) as d:
        tmp=Path(d)
        names,room_list,nicks=reader.load_contacts(root,tmp,access)
        groups={ident(root,room):(room,title.strip() or '未命名群聊') for room,title in room_list if room.endswith('@chatroom')}
        yield root,tmp,access,names,groups,nicks

def groups():
    with contacts() as (_,__,___,names,rooms,nicks):
        items=[dict(id=i,name=v[1]) for i,v in rooms.items()]
        return dict(groups=sorted(items,key=lambda item:item['name'].casefold()),today=wxtime.fmt(time.time(),'%Y-%m-%d'))

KINDS=dict(text='文本',image='图片',voice='语音',video='视频',emoji='表情',file='文件',link='链接',
           quote='引用回复',record='合并转发',miniapp='小程序',channels='视频号',notice='公告',solitaire='接龙',
           transfer='转账',redpacket='红包',location='位置',card='名片',call='通话')
def convert(r):
    base=int(r['类型代码'])
    if base in (10000,10002): return
    raw=r['原始内容']
    sub=0
    if base==49:
        match=re.search(r'<type>\s*(?:<!\[CDATA\[)?(\d{1,8})',raw)
        sub=int(match[1]) if match else 0
        if sub==62 or r['内容'].startswith('[拍一拍]'): return
    try:
        kind,text,extra=wxparse.parse(base,sub,raw)
        if kind=='pat':return
        if kind=='quote' and extra:
            text+='\n↳ 回复 '+extra['ref_who']+'  '+extra['ref']
        if kind=='other' or (kind=='record' and not (extra or {}).get('n')):text=r['内容']
    except Exception:
        kind,text='other',r['内容']
    typ='笔记' if sub==24 else KINDS.get(kind,r['消息类型'])
    return dict(date=r['时间'][:10],clock=r['时间'][11:19],who=r['发送者'],kind=typ,text=text or r['内容'])

def read(req):
    a,b=req.get('start',''),req.get('end','')
    try:
        if not all(isinstance(x,str) and re.fullmatch(r'\d{4}-\d\d-\d\d',x) for x in (a,b)):raise ValueError
        span=(date.fromisoformat(b)-date.fromisoformat(a)).days
        if span<0 or date.fromisoformat(b)>wxtime.now().date():raise ValueError
        if span>30:raise Notice('每次最多读取 31 天，请缩短日期范围。')
        lo,hi=wxtime.when(a),wxtime.until(b)-1
    except (SystemExit,ValueError,OverflowError,OSError):
        raise Notice('请选择有效的日期范围，截止日期不能晚于今天。') from None
    with contacts() as (root,tmp,access,names,rooms,nicks):
        key=req.get('group','')
        if key not in rooms:raise Notice('群聊已变化，请刷新列表并重新选择。')
        room,name=rooms[key]
        shards=reader.message_shards(root)
        if not shards or not all(reader.verify_database(p,access) for p in shards):
            raise Notice('本机消息库暂不可读。请检查电脑微信的同步状态，再重试。')
        signature=[(p.name,p.stat().st_size,p.stat().st_mtime_ns) for f in shards
                   for p in (f,Path(str(f)+'-wal')) if p.is_file()]
        version=hashlib.sha256(json.dumps([key,a,b,signature]).encode()).hexdigest()
        if req.get('version')==version:return dict(unchanged=True)
        # 导出器原有接口在部分分片读取失败时可能静默跳过，逐片计数复核。
        audit=reader.audit_group(root,tmp,access,room,lo,hi)
        rows=reader.export_rows(root,tmp,access,room,names,nicks.get(room,{}),lo,hi)
        if audit['rows']!=len(rows):
            raise Notice('微信正在更新这段记录，请稍后重新读取。')
        clean=[]
        for r in rows:
            item=convert(r)
            if item:clean.append(item)
        return dict(group=key,name=name,start=a,end=b,rows=clean,skipped=len(rows)-len(clean),version=version)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def send_data(self,status,obj):
        page=isinstance(obj,bytes)
        body=obj if page else json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode()
        self.send_response(status)
        self.send_header('Content-Type',('text/html' if page else 'application/json')+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy',"default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        try:self.wfile.write(body)
        except OSError:pass
    def valid_host(self):
        return self.headers.get('Host')=='127.0.0.1:'+str(self.server.server_port)
    def do_GET(self):
        if self.path!='/' or not self.valid_host():return self.send_data(404,{})
        self.send_data(200,(BASE/'index.html').read_bytes())
    def do_POST(self):
        global last_seen,closing_at
        if (not self.valid_host() or self.headers.get('Origin')!='http://'+self.headers['Host']
          or self.headers.get('Content-Type')!='application/json'
          or not secrets.compare_digest(self.headers.get('X-Local-Session','').encode(),SESSION.encode())):
            return self.send_data(403,dict(error='本次连接已结束，请重新启动群智管家。'))
        last_seen=time.monotonic()
        closing_at=None
        try:
            size=int(self.headers.get('Content-Length',0))
            if size<2 or size>4096:return self.send_data(400,{})
            req=json.loads(self.rfile.read(size))
            if not isinstance(req,dict):return self.send_data(400,{})
            if self.path=='/ping':return self.send_data(200,{})
            if self.path=='/leave':
                closing_at=time.monotonic()+2
                return self.send_data(200,{})
            if self.path=='/open':
                open_wechat()
                return self.send_data(200,dict(ok=True))
            with LOCK:
                if self.path=='/groups': result=groups()
                elif self.path=='/read':result=read(req)
                else:return self.send_data(404,{})
            self.send_data(200,result)
        except Notice as exc:self.send_data(422,dict(error=str(exc)))
        except Exception:self.send_data(500,dict(error='读取失败。请核对微信账号、本机导出配置和 D 盘可用空间，再点重试。'))

def serve():
    global last_seen
    if not EDGE.exists():raise Notice('没有找到 Microsoft Edge。')
    class LocalServer(ThreadingHTTPServer):
        allow_reuse_address=False
        daemon_threads=False
    with LocalServer(('127.0.0.1',48627),Handler) as http:
        url='http://127.0.0.1:'+str(http.server_port)+'/#'+SESSION
        subprocess.Popen([str(EDGE),'--user-data-dir='+str(ROOT/'窗口'),'--disk-cache-dir='+str(ROOT/'缓存'),
                          '--no-first-run','--no-default-browser-check','--disable-sync','--disable-background-mode',
                          '--app='+url],cwd=BASE)
        print('群智管家已启动。关闭本窗口可立即停止本机读取服务。')
        http.timeout=0.5
        last_seen=time.monotonic()
        while time.monotonic()-last_seen<240 and (closing_at is None or time.monotonic()<closing_at):
            http.handle_request()
if __name__=='__main__':serve()

