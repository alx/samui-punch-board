#!/usr/bin/env python3
"""Read the Koh Samui punch machine. No live video or signed URLs go to Git."""
import argparse, datetime as dt, json, logging, os, select, sqlite3, subprocess as sp
from contextlib import ExitStack, closing
import sys, time, threading, uuid, fcntl
from pathlib import Path
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
STATE = ROOT / '.state'
PAGE = ROOT / 'site'
ICT = dt.timezone(dt.timedelta(hours=7))
URL = 'https://www.youtube.com/watch?v=UNbOvsRAx9U'
CODES = ['abcdef','bc','abdeg','abcdg','bcfg','acdfg','acdefg','abc','abcdefg','abcdfg']
POINTS = [(16,3),(28,12),(28,35),(16,44),(3,35),(3,12),(16,23)]
W,H = 338,293

def decode(mask, digits):
    img = cv2.resize(mask, (32*digits,48), interpolation=cv2.INTER_LINEAR)
    result = ''
    for cell in np.hsplit(img,digits):
        levels = [cell[y-3:y+4,x-3:x+4].mean()/255 for x,y in POINTS]
        if any(.17 < l < .27 for l in levels):
            return None
        code = ''.join(c for c,l in zip('abcdefg',levels) if l>=.27)
        if not code and not result:
            continue
        if code not in CODES:
            return None
        result += str(CODES.index(code))
    return int(result) if result else None

def detect(frame, args):
    b,g,r = cv2.split(frame.astype(np.int16))
    mask = ((r>=args.threshold)&(r-g>30)&(r-b>15)).astype('uint8')*255
    if args.box:
        boxes = [args.box]
    else:
        merged = cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((3,7),np.uint8))
        boxes = [cv2.boundingRect(c) for c in cv2.findContours(merged,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]]
        boxes = sorted((q for q in boxes if 6<=q[3]<=78 and 1.05<=q[2]/q[3]<=3.8),
                       key=lambda q:q[2]*q[3],reverse=True)
    for x,y,w,h in boxes:
        crop = mask[y:y+h,x:x+w]
        if .07 < crop.mean()/255 < .83:
            value = decode(crop,args.digits)
            if value is not None:
                return value,(x,y,w,h)
    return None,None

class Punch:
    """Only accept a stable plateau following a reset or several rising values."""
    def __init__(self):
        self.last = self.prev = None
        self.since = self.until = self.blank = self.sampled = -100.
        self.count = self.rises = 0

    def feed(self,v,t):
        if t-self.sampled>2:
            self.__init__()
        self.sampled=t
        if v!=self.last:
            self.since=t
            self.last=v
            self.count=0
        self.count+=1
        if v is None:
            if t-self.since>2:
                self.prev=None
                self.rises=0
                self.until=-100
            return
        if v==0:
            if t-self.since>=.5:
                self.until=t+12
                self.rises=0
            self.prev=0
            return
        if self.prev is not None and v!=self.prev:
            self.rises=self.rises+1 if v>self.prev else 0
            if self.rises>=2:
                self.until=t+8
        self.prev=v
        if t<=self.until and t-self.since>=1.4 and self.count>=6:
            self.until=-100
            self.rises=0
            return v

def database(path):
    db=sqlite3.connect(path)
    db.execute('CREATE TABLE IF NOT EXISTS hits(id TEXT PRIMARY KEY,score INTEGER,at INTEGER)')
    db.execute('CREATE INDEX IF NOT EXISTS by_score ON hits(score DESC,at)')
    db.execute('CREATE INDEX IF NOT EXISTS by_time ON hits(at)')
    return db

def snapshot(db,now):
    day=now.astimezone(ICT).replace(hour=0,minute=0,second=0,microsecond=0)
    def top(start):
        rows=db.execute('SELECT id,score,at FROM hits WHERE at>=? ORDER BY score DESC,at,id LIMIT 50',(start,))
        return dict(total=db.execute('SELECT count(*) FROM hits WHERE at>=?',(start,)).fetchone()[0],
                    rows=[dict(id=i,score=s,at=t,source='Reader') for i,s,t in rows])
    return dict(day=day.date().isoformat(),today=top(int(day.timestamp()*1000)),all=top(0),
                lastPunch=db.execute('SELECT max(at) FROM hits').fetchone()[0])

def write(page,data):
    target=page/'scores.json'
    body=json.dumps(data,indent=2)+'\n'
    if target.exists() and target.read_text()==body:
        return False
    tmp=target.with_suffix('.tmp')
    tmp.write_text(body)
    os.replace(tmp,target)
    return True

def publish(page):
    def git(*args):
        return sp.run(['git',*args],cwd=page,env={**os.environ,'GIT_TERMINAL_PROMPT':'0'},
                      check=True,capture_output=True,text=True,timeout=60).stdout.strip()
    if Path(git('rev-parse','--show-toplevel')).resolve()!=page.resolve() or git('branch','--show-current')!='gh-pages':
        raise RuntimeError('Expected independent gh-pages checkout inside site/')
    git('add','--','scores.json')
    if git('diff','--cached','--name-only','--','scores.json'):
        git('commit','--only','-m','Update punch rankings','--','scores.json')
    if git('rev-parse','HEAD')!=git('rev-parse','origin/gh-pages'):
        git('push','origin','HEAD:gh-pages')

def sync(push):
    db=database(STATE/'scores.db')
    due=0
    while True:
        try:
            if write(PAGE,snapshot(db,dt.datetime.now(ICT))):
                logging.info('Updated scores.json')
            if push and time.monotonic()>=due:
                due=time.monotonic()+300
                publish(PAGE)
        except Exception as exc:
            logging.warning('Sync failed (%s), will retry. Check Git credentials and branch.',type(exc).__name__)
        time.sleep(5)

def pipe_streamlink(url):
    """Run in a child so even a blocked plugin or read can be stopped."""
    from streamlink import Streamlink
    session = Streamlink()
    session.set_option('http-timeout', 15)
    session.set_option('stream-timeout', 20)
    streams = session.streams(url)
    quality = next((q for q in ('1080p', '1080p60', '720p', '720p60', 'best')
                    if q in streams), None)
    if quality is None:
        raise RuntimeError('No playable stream')
    print(f'Streamlink selected {quality}', file=sys.stderr, flush=True)
    with closing(streams[quality].open()) as stream:
        while chunk := stream.read(65536):
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()


def stop_child(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    proc.stdout.close()


def frames(source, backend='yt-dlp'):
    with ExitStack() as children:
        pipe = None
        if backend == 'streamlink':
            reader = sp.Popen([sys.executable, __file__, '--pipe-streamlink', source],
                              stdout=sp.PIPE, stdin=sp.DEVNULL)
            children.callback(stop_child, reader)
            pipe = reader.stdout
            source = 'pipe:0'
        elif backend == 'yt-dlp' and source.startswith('https://www.youtube.com/'):
            source = sp.check_output([sys.executable,'-m','yt_dlp','--no-playlist','--quiet',
                '--compat-options','no-certifi','--js-runtimes','node','--socket-timeout','15',
                '-f','bestvideo[height<=1080]/best','-g',source],timeout=90,text=True).splitlines()[0]
        yield from decode_frames(source, pipe)


def decode_frames(source, pipe):
    # Coordinates relative to the 1780 x 1001 daytime reference.
    vf='fps=6,crop=iw*0.19:ih*0.293:iw*0.693:ih*0.06,scale=338:293'
    p=sp.Popen(['ffmpeg','-nostdin','-loglevel','error','-threads','2','-i',source,
                '-an','-vf',vf,'-pix_fmt','bgr24','-f','rawvideo','pipe:1'],
               stdin=pipe,stdout=sp.PIPE,stderr=sp.DEVNULL,bufsize=0)
    try:
        while True:
            data=bytearray()
            while len(data)<W*H*3:
                if not select.select([p.stdout],[],[],35)[0]:
                    raise TimeoutError()
                chunk=os.read(p.stdout.fileno(),W*H*3-len(data))
                if not chunk:
                    raise EOFError()
                data.extend(chunk)
            yield np.frombuffer(data,np.uint8).reshape(H,W,3)
    finally:
        stop_child(p)

def sessions(source, backend):
    """Yield a fresh frame index for each connection. Never join two punches."""
    if not source.startswith('https://www.youtube.com/'):
        try:
            yield from enumerate(frames(source, 'direct'))
        except EOFError:
            return
        return
    choices = ('streamlink', 'yt-dlp') if backend == 'auto' else (backend,)
    backoff = 5
    while True:
        for name in choices:
            logging.info('Connecting via %s', name)
            try:
                for i, frame in enumerate(frames(source, name)):
                    if i == 0:
                        logging.info('Receiving video via %s', name)
                    if i == 60:
                        backoff = 5
                    yield i, frame
            except (OSError, sp.SubprocessError, EOFError, IndexError) as exc:
                logging.warning('%s stopped (%s)', name, type(exc).__name__)
        logging.warning('Reconnecting in %ds', backoff)
        time.sleep(backoff)
        backoff = min(180, backoff*2)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--backend', choices=['auto','streamlink','yt-dlp'], default='auto',
                        help='YouTube reader (auto tries Streamlink then yt-dlp)')
    parser.add_argument('--push',action='store_true')
    parser.add_argument('--probe',action='store_true',help='Only inspect frames and save local crop')
    parser.add_argument('--source',default=URL)
    parser.add_argument('--digits',type=int,choices=[3,4],default=3)
    parser.add_argument('--threshold',type=int,default=165)
    parser.add_argument('--box',type=int,nargs=4,metavar=('X','Y','WIDTH','HEIGHT'))
    args=parser.parse_args()
    if args.box:
        x,y,w,h=args.box
        if min(x,y)<0 or min(w,h)<1 or x+w>W or y+h>H:
            parser.error('Box must fit the 338 by 293 crop')
    if args.source!=URL and not args.probe:
        parser.error('Use --probe for alternate inputs')
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(message)s')
    STATE.mkdir(exist_ok=True)
    if not PAGE.exists():
        import shutil
        shutil.copytree(ROOT/'web',PAGE)
    if not args.probe:
        lock=open(STATE/'collector.lock','w')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        db=database(STATE/'scores.db')
        threading.Thread(target=sync,args=(args.push,),daemon=True).start()
    for i,frame in sessions(args.source, args.backend):
        if i == 0:
            detector = Punch()
        v,box=detect(frame,args)
        result=detector.feed(v,i/6)
        if args.probe and (i%6==0 or result):
            cv2.imwrite(str(STATE/'crop.png'),frame)
            logging.info('LED %s box %s punch %s',v,box,result)
        if result and not args.probe:
            now=int(time.time()*1000)
            with db:
                db.execute('INSERT INTO hits VALUES(?,?,?)',(str(uuid.uuid4()),result,now))
            logging.info('Punch %d',result)


if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--pipe-streamlink':
        try:
            pipe_streamlink(sys.argv[2])
        except BrokenPipeError:
            pass
        except Exception as exc:
            # Plugin exception messages can contain signed media URLs.
            sys.exit(f'Streamlink failed ({type(exc).__name__})')
    else:
        main()
