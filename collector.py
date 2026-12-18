#!/usr/bin/env python3
"""Read the Koh Samui punch machine. No live video or signed URLs go to Git."""
import argparse, datetime as dt, json, logging, os, select, sqlite3, subprocess as sp
from collections import deque
from contextlib import ExitStack, closing
import hashlib
from functools import lru_cache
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

# Rightmost cell centre in the 338x293 crop. A lone zero can be centred. Pitch accounts
# for the camera's tilt. The score rises slightly from left to right.
DEFAULT_CENTER=(150,215)
LAMPS=((108,134,46,27),(92,245,29,35),(132,242,33,34))
PROBES=((1,-5),(5,-3),(4,2),(-1,5),(-5,3),(-4,-2),(0,0))


def panel_lit(frame,center=DEFAULT_CENTER):
    dx,dy=center[0]-149,center[1]-215
    lights=[]
    for x,y,w,h in LAMPS:
        tile=frame[y+dy:y+dy+h,x+dx:x+dx+w]
        white=(tile.min(axis=2)>188).mean()
        lights.append(.045<white<.85)
    # Require the top strip and at least one lower lamp, not a single reflection.
    return lights[0] and any(lights[1:])


def digit_centers(center):
    x,y=center
    return [(x-33,y+3),(x-16,y+2),(x,y)]


def align_zero(cx,cy):
    """Match the idle zero to its nearest physical cell, never shift a whole digit."""
    x,y=min(digit_centers(DEFAULT_CENTER),key=lambda pt:abs(pt[0]-cx))
    if abs(cx-x)>6 or abs(cy-y)>7:
        return None
    return DEFAULT_CENTER[0]+cx-x,DEFAULT_CENTER[1]+cy-y


def panel_rect(center):
    # The complete panel marked on the 338x293 reference, including its bezel.
    return center[0]-56,center[1]-28,78,49


def led_core(frame,threshold):
    b,g,r=cv2.split(frame.astype(np.int16))
    # Overexposed segments are warm white inside a red halo. Do not
    # mistake that halo for the middle bar of a zero.
    hot=(r>=max(225,threshold)) & (g>=175) & (r>=b-8)
    red=(r>=threshold) & (r-g>=105) & (r-b>=85) & (g<100)
    return hot | red


# Absolute segment centres (a,b,c,d,e,f,g) measured from the three full
# height eights. The smaller idle ring has a different baseline and height.
SCORE_POINTS=(
    ((119,203),(124,207),(121,218),(115,223),(111,218),(114,208),(117,213)),
    ((136,202),(140,206),(138,216),(132,221),(128,217),(131,206),(134,211)),
    ((152,200),(157,205),(154,215),(149,220),(145,215),(147,205),(151,210)),
)


def score_points(center):
    dx,dy=center[0]-149,center[1]-215
    return tuple(tuple((x+dx,y+dy) for x,y in cell) for cell in SCORE_POINTS)


def score_levels(core,points,left,top):
    return [int(core[y-top-1:y-top+2,x-left-1:x-left+2].sum()) for x,y in points]


# Sample every possible translation of the entire display together. Moving
# individual digits independently can turn glare into a valid extra stroke.
_OFFSETS=np.array([(x,y) for y in range(-3,4) for x in range(-3,4)])
_GRID=np.asarray(SCORE_POINTS).reshape(1,21,2)+_OFFSETS[:,None,:]-(149,215)
_DIGITS={sum(1<<i for i,k in enumerate('abcdefg') if k in code):str(d)
         for d,code in enumerate(CODES)}
_DIGITS[0]=' '


def full_score(tile,threshold):
    # The green channel retains contrast inside the saturated red halo.
    # Preserve the pure-red response of non-blooming LED segments.
    b,g,r=cv2.split(tile.astype(np.int16))
    light=np.where(r>=threshold,g,0)
    if (light>=175).sum()<20:
        light[(r>=threshold)&(r-g>=105)&(r-b>=85)&(g<100)]=255
    smooth=cv2.blur(light.astype(np.float32),(3,3))
    levels=smooth[_GRID[:,:,1]+19,_GRID[:,:,0]+44]
    # Even a single 1 needs two lit strokes. Ignore the brightest outlier.
    peak=float(np.partition(levels.max(axis=0),-2)[-2])
    if peak<180 or smooth.std()<12:
        return None
    cutoff=max(170,peak*.82)
    # Choose the alignment with the strongest simultaneous strokes, before
    # decoding. Never shift to force an otherwise invalid pattern to match.
    strength=np.maximum(levels-cutoff+20,0).sum(axis=1)
    best=int(strength.argmax())
    samples=levels[best]
    if np.min(np.abs(samples-cutoff))<5:
        return None
    masks=(samples.reshape(3,7)>=cutoff) @ (1<<np.arange(7))
    digits=''.join(_DIGITS.get(mask,'?') for mask in masks).lstrip()
    if not digits.isdigit():
        return None
    return int(digits)


def read_panel(frame,center,threshold):
    value,box=read_aligned(frame,center,threshold)
    if value is not None:
        return value,box
    # Rescaling a stream can shift the strokes by a pixel. Only retry
    # bright frames, and reject conflicting readings across nearby offsets.
    x,y=center
    if led_core(frame[y-19:y+13,x-44:x+12],threshold).sum()<20:
        return None,None
    matches={}
    for dx,dy in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(-1,-1),(1,-1),(-1,1)):
        value,box=read_aligned(frame,(x+dx,y+dy),threshold)
        if value is not None:
            matches.setdefault(value,[]).append(box)
    if len(matches)==1:
        value,boxes=next(iter(matches.items()))
        if len(boxes)>=2:
            return value,boxes[0]
    return None,None


def read_aligned(frame,center,threshold):
    x,y=center
    left,top=x-44,y-19
    tile=frame[top:y+13,left:x+12]
    core=led_core(tile,threshold)
    b,g,r=cv2.split(tile.astype(np.int16))
    if ((r-g>32)&(r-b>20)&(r>145)).sum()<10:
        return None,None
    box=(left,top,56,32)
    value=full_score(tile,threshold)
    if value is not None:
        return value,box
    # Only use the small font if there is no light in the upper score band.
    # This prevents the bottom loops of 888 from registering as three zeros.
    if core[2:10,3:-2].sum()>8:
        return None,None
    compact=[]
    for cx,cy in digit_centers(center):
        levels=score_levels(core,[(cx+u,cy+v) for u,v in PROBES],left,top)
        if max(levels)<3:
            compact.append(' ')
            continue
        code=''.join(c for c,n in zip('abcdefg',levels) if n>=5)
        if code not in CODES or 4 in levels:
            return None,None
        compact.append(str(CODES.index(code)))
    result=''.join(compact).lstrip()
    if result.rstrip()=='0':
        return 0,box
    if result.isdigit():
        return int(result),box
    return None,None


def photo_score(player,center=DEFAULT_CENTER,threshold=165):
    """Project the synchronized 480x360 player view back to OCR coordinates."""
    if player is None or player.shape[:2]!=(360,480):
        return None
    # Invert the two normalized FFmpeg crops in decode_frames.
    mapping=np.float32([[.19*960/W,0,(.693-.50)*960],
                        [0,.293*540/H,(.06-.12)*540]])
    frame=cv2.warpAffine(player,mapping,(W,H),flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP)
    return read_panel(frame,center,threshold)[0]


def load_center():
    path=STATE/'calibration.json'
    if path.exists():
        try:
            config=json.loads(path.read_text())
            x,y=config['center']
            if type(x) is int and type(y) is int:
                anchor=align_zero(x,y)
                if anchor and (config.get('version') is None or anchor==(x,y)):
                    if anchor!=(x,y):
                        logging.info('Corrected legacy idle-zero alignment %s to %s',(x,y),anchor)
                    return anchor
        except (ValueError,TypeError,KeyError,OSError):
            pass
        logging.warning('Invalid calibration. Using factory centre.')
    return DEFAULT_CENTER


def detect(frame, args):
    if not args.box and args.digits==3 and not getattr(args,'scan',False):
        return read_panel(frame,getattr(args,'center',DEFAULT_CENTER),args.threshold)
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
        self.count = self.rises = self.missing = 0

    def feed(self,v,t):
        if t-self.sampled>2:
            self.__init__()
        self.sampled=t
        # Bridge at most two unreadable samples per positive plateau.
        # Neither missing samples nor a conflicting digit can confirm a hit.
        if v is None and self.last and self.missing<2:
            self.missing+=1
            return
        if v!=self.last:
            self.missing=0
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
        if t<=self.until and t-self.since>=1.4 and self.count>=8:
            self.until=-100
            self.rises=0
            return v

def database(path):
    db=sqlite3.connect(path)
    db.execute('CREATE TABLE IF NOT EXISTS hits(id TEXT PRIMARY KEY,score INTEGER,at INTEGER)')
    db.execute('CREATE INDEX IF NOT EXISTS by_score ON hits(score DESC,at)')
    db.execute('CREATE INDEX IF NOT EXISTS by_time ON hits(at)')
    db.execute('CREATE TABLE IF NOT EXISTS captures(id TEXT PRIMARY KEY, historic INTEGER, jpeg BLOB)')
    db.execute('CREATE TABLE IF NOT EXISTS camera(slot INTEGER PRIMARY KEY CHECK(slot=1), at INTEGER, jpeg BLOB)')
    db.execute('CREATE TABLE IF NOT EXISTS camera_version(slot INTEGER PRIMARY KEY, version TEXT)')
    return db


@lru_cache(maxsize=1)
def face_detector():
    model=ROOT/'models/face_detection_yunet_2023mar.onnx'
    if hashlib.sha256(model.read_bytes()).hexdigest() != '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4':
        raise OSError('Invalid YuNet model. Restore models/ from Git.')
    return cv2.FaceDetectorYN.create(str(model),'',(480,360),0.90,0.30,5000)


def display_rect(box,width,height):
    # Map the OCR box through the two normalized crops used in decode_frames.
    x,y,w,h=box
    def horizontal(u):
        return round(width*(0.693+0.19*u/W-0.50)/0.50)
    def vertical(v):
        return round(height*(0.06+0.293*v/H-0.12)/0.6667)
    return (max(0,horizontal(x)-1), max(0,vertical(y)-1),
            min(width,horizontal(x+w)+1), min(height,vertical(y+h)+1))


def blur_faces(image,box=None):
    height,width=image.shape[:2]
    detector=face_detector()
    detector.setInputSize((width,height))
    _,faces=detector.detect(image)
    if faces is None:
        return image
    result=image.copy()
    for face in faces:
        x,y,w,h=face[:4]
        if face[-1]<0.90 or min(w,h)<16:
            continue
        x1,y1=max(0,int(x-.1*w)),max(0,int(y-.1*h))
        x2,y2=min(width,round(x+1.1*w)),min(height,round(y+1.1*h))
        if x1>=x2 or y1>=y2:
            continue
        roi=result[y1:y2,x1:x2]
        mask=np.zeros(roi.shape[:2],np.uint8)
        cv2.ellipse(mask,(round(x+w/2)-x1,round(y+h/2)-y1),
                    (round(.60*w),round(.60*h)),0,0,360,255,-1)
        blurred=cv2.GaussianBlur(roi,(0,0),max(6,w/5))
        cv2.copyTo(blurred,mask,roi)
    if box is not None:
        x1,y1,x2,y2=display_rect(box,width,height)
        if x2>x1 and y2>y1:
            result[y1:y2,x1:x2]=image[y1:y2,x1:x2]
    return result


def player_jpeg(image,box=None):
    image=blur_faces(image,box)
    ok,encoded=cv2.imencode('.jpg',image,[cv2.IMWRITE_JPEG_QUALITY,85])
    return encoded.tobytes() if ok else None


def session_start(now):
    local=now.astimezone(ICT)
    start=local.replace(hour=10,minute=0,second=0,microsecond=0)
    return start if local>=start else start-dt.timedelta(days=1)


def record(db, score, at, player, box=None):
    day=session_start(dt.datetime.fromtimestamp(at/1000,ICT))
    start=int(day.timestamp()*1000)
    with db:
        key=str(uuid.uuid4())
        if player is not None:
            try:
                jpeg=player_jpeg(player,box)
            except (cv2.error,AttributeError,OSError):
                logging.exception('Capture failed, keeping score')
                jpeg=None
            if jpeg:
                # Keep the existing historic values (0 daily, 1 all-time).
                # A non-record photo uses -1, including ties.
                level=-1
                if not db.execute('SELECT 1 FROM hits WHERE at>=? AND score>=? LIMIT 1',
                                  (start,score)).fetchone():
                    level=int(not db.execute('SELECT 1 FROM hits WHERE score>=? LIMIT 1',
                                             (score,)).fetchone())
                db.execute('INSERT INTO captures VALUES(?,?,?)',(key,level,jpeg))
        db.execute('INSERT INTO hits VALUES(?,?,?)',(key,score,at))
    return key


def update_camera(db,at,image,box=None,*,force=False):
    # Thailand has a whole-hour offset. UTC and ICT hours start at the same instant.
    last=db.execute("SELECT at FROM camera JOIN camera_version USING(slot) WHERE slot=1 AND version='yunet-v1'").fetchone()
    if not force and last and last[0]//3600000 >= at//3600000:
        return False
    try:
        jpeg=player_jpeg(image,box)
    except (cv2.error,AttributeError,OSError):
        logging.exception('Camera snapshot failed')
        return False
    if not jpeg:
        return False
    with db:
        db.execute("INSERT OR REPLACE INTO camera_version VALUES(1,'yunet-v1')")
        db.execute('INSERT OR REPLACE INTO camera VALUES(1,?,?)',(at,jpeg))
    return True


class CameraSchedule:
    """Refresh at first confirmed open and each reopening, even in the same hour."""
    def __init__(self):
        self.last_known=None
        self.due=0
        self.retry=0

    def observe(self,db,state,now,image,box):
        if state=='closed':
            self.last_known='closed'
            self.retry=0
        opening=state=='open' and self.last_known!='open'
        if (not opening and now<self.due) or now<self.retry:
            return False
        saved=update_camera(db,int(now*1000),image,box,force=opening)
        self.due=min(now+60,(int(now)//3600+1)*3600)
        if opening and not saved:
            self.retry=now+10
        if saved:
            if opening:
                self.last_known='open'
            logging.info('Saved %s machine camera snapshot','opening' if opening else 'hourly')
        return opening and saved


def export_photos(db,page):
    cam=db.execute('SELECT at,jpeg FROM camera WHERE slot=1').fetchone()
    if cam:
        path=page/'camera.jpg'
        if not path.exists() or path.read_bytes()!=cam[1]:
            tmp=path.with_suffix('.tmp')
            tmp.write_bytes(cam[1])
            os.replace(tmp,path)

    for (key,) in db.execute('SELECT id FROM captures'):
        path=page/'captures'/(str(uuid.UUID(key))+'.jpg')
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            tmp=path.with_suffix('.tmp')
            tmp.write_bytes(db.execute('SELECT jpeg FROM captures WHERE id=?',(key,)).fetchone()[0])
            os.replace(tmp,path)

def tarp_visible(frame):
    """Look for blue fabric with distributed stripe/fold contrast in the fixed ROI."""
    hue, sat, value = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    blue = (hue >= 95) & (hue <= 135) & (sat >= 43) & (value >= 45)
    # Check individual tiles so one bright edge or flat blue panel is insufficient.
    def tiles(a):
        return a[10:250,15:295].reshape(6,40,7,40)
    coverage = tiles(blue).mean(axis=(1,3))
    contrast = tiles(cv2.GaussianBlur(value,(5,5),0)).std(axis=(1,3))
    return bool(blue.mean() >= .65 and ((coverage >= .6) & (contrast >= 7)).mean() >= .45)


class Machine:
    """One observation per second. Publish only stable states with limited heartbeats."""
    def __init__(self):
        self.lock = threading.RLock()
        self.publish_now = threading.Event()
        self.reset()

    def reset(self):
        with self.lock:
            self.state = self.candidate = 'unknown'
            self.count = self.observed = self.reported = 0
            self.last_signal = 0

    def observe(self, covered, digits, now):
        with self.lock:
            signal = 'open' if digits else 'closed' if covered else 'unknown'
            self.observed = now
            self.count = self.count+1 if signal == self.candidate else 1
            self.candidate = signal
            if signal != 'unknown':
                self.last_signal = now
            if signal == 'unknown' and now-self.last_signal < 60:
                return
            required=3
            if signal=='closed':
                required=30 if self.state=='open' else 6
            if self.count >= required and signal != self.state:
                self.state = signal
                self.reported = now

    def status(self, now):
        with self.lock:
            if not self.observed or now-self.observed > 45:
                return dict(state='unknown', observedAt=None)
            if self.observed-self.reported >= 600:
                self.reported = self.observed
            return dict(state=self.state, observedAt=int(self.reported*1000) if self.reported else None)


def snapshot(db,now,machine=None):
    day=session_start(now)
    def top(start):
        rows=db.execute('SELECT hits.id,score,at,historic FROM hits LEFT JOIN captures USING(id) WHERE at>=? ORDER BY score DESC,at,hits.id LIMIT 50',(start,))
        return dict(total=db.execute('SELECT count(*) FROM hits WHERE at>=?',(start,)).fetchone()[0],
                    rows=[dict(id=i,score=s,at=t,source='Reader',**(
                        dict(photo=f'captures/{i}.jpg',dailyRecord=h>=0,allTimeRecord=h==1)
                        if h is not None else {})) for i,s,t,h in rows])
    status = machine.status(now.timestamp()) if machine else dict(state='unknown', observedAt=None)
    cam=db.execute('SELECT at FROM camera WHERE slot=1').fetchone()
    return dict(camera={'image':'camera.jpg','capturedAt':cam[0]} if cam else None,
                machine=status,day=day.date().isoformat(),today=top(int(day.timestamp()*1000)),all=top(0),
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

class PublishError(RuntimeError):
    """An actionable diagnostic safe for the service journal."""


def git_failure(exc):
    # Avoid logging credentials, remote URLs, paths or arbitrary hook output.
    error=(exc.stderr or '').lower()
    hints=[
        (('non-fast-forward','fetch first','failed to update ref','cannot lock ref'),
         'branch advanced during sync, will fetch again'),
        (('authentication failed','could not read username','permission denied','403','repository not found'),
         'check GitHub access for the service user'),
        (('could not resolve','unable to access','connection timed out','network is unreachable'),
         'check network access to the Git remote'),
        (('index.lock',),'another Git operation may be running'),
        (('author identity unknown','unable to auto-detect email'),'configure Git user.name and user.email in site/'),
    ]
    detail=next((msg for keys,msg in hints if any(k in error for k in keys)),
                'inspect git -C site status --short --branch')
    return PublishError(f'git {exc.cmd[1]} exited {exc.returncode}: {detail}')


def publish(page):
    def git(*args):
        try:
            return sp.run(['git',*args],cwd=page,env={**os.environ,'GIT_TERMINAL_PROMPT':'0','LC_ALL':'C'},
                          check=True,capture_output=True,text=True,timeout=60).stdout.strip()
        except sp.CalledProcessError as exc:
            raise git_failure(exc) from None
        except sp.TimeoutExpired:
            raise PublishError(f'git {args[0]} timed out after 60s') from None
    if Path(git('rev-parse','--show-toplevel')).resolve()!=page.resolve() or git('branch','--show-current')!='gh-pages':
        raise PublishError('Expected independent gh-pages checkout inside site/')
    paths=['scores.json']
    if (page/'camera.jpg').is_file() and not (page/'camera.jpg').is_symlink():
        paths.append('camera.jpg')
    for path in (page/'captures').glob('*.jpg'):
        try:
            if str(uuid.UUID(path.stem))==path.stem and not path.is_symlink():
                paths.append(str(path.relative_to(page)))
        except ValueError:
            continue
    git('add','--',*paths)
    if git('diff','--cached','--name-only','--',*paths):
        git('commit','--only','-m','Update punch rankings and machine state','--',*paths)
    # Keep the local data commit even if offline or the remote moved.
    git('fetch','--no-tags','origin','refs/heads/gh-pages:refs/remotes/origin/gh-pages')
    head=git('rev-parse','HEAD')
    upstream=git('rev-parse','origin/gh-pages')
    if head==upstream:
        return
    base=git('merge-base',head,upstream)
    def changed(tip):
        return set(filter(None,git('diff','--no-renames','--name-only','-z',base,tip).split('\0')))
    if changed(head)-set(paths):
        raise PublishError('Unpublished non-collector files in site/. Review local commits.')
    if base!=upstream:
        static={'index.html','style.css','board.js','share.jpg','cam.webp','glove.svg',
                'cup.svg','BarlowCondensed_700Bold_Italic.ttf','OFL.txt','.nojekyll'}
        if changed(upstream)-static:
            raise PublishError('Remote data or unknown files changed. Check for another publisher before syncing site/.')
        if git('status','--porcelain','--untracked-files=normal'):
            raise PublishError('Local edits in site/. Review before integrating the website update.')
        # Only disjoint generated data and static assets reach this point.
        # A normal merge keeps the original scores commit and never force-pushes.
        git('merge','--no-edit','--no-autostash',upstream)
        logging.info('Integrated website changes from gh-pages %s',upstream[:8])
        if git('rev-parse','HEAD')==upstream:
            return
    git('push','origin','HEAD:gh-pages')
    logging.info('Published gh-pages %s',git('rev-parse','--short','HEAD'))

def sync(push, machine):
    db=database(STATE/'scores.db')
    due=time.monotonic()+20  # allow the initial connection and classification
    while True:
        try:
            with machine.lock, db:
                urgent=machine.publish_now.is_set()
                machine.publish_now.clear()
                db.execute('BEGIN')
                data=snapshot(db,dt.datetime.now(ICT),machine)
                export_photos(db,PAGE)
            if write(PAGE,data):
                logging.info('Updated scores.json')
            if push and (urgent or time.monotonic()>=due):
                due=time.monotonic()+300
                publish(PAGE)
        except PublishError as exc:
            logging.warning('Sync failed: %s. Retrying in 60s.',exc)
            due=time.monotonic()+60
        except Exception as exc:
            logging.warning('Local score sync failed (%s), will retry.',type(exc).__name__)
        machine.publish_now.wait(5)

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


def frames(source, backend='yt-dlp', history=None):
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
        yield from decode_frames(source, pipe, history)


def decode_frames(source, pipe, history):
    # Coordinates relative to the 1780 x 1001 daytime reference.
    vf='fps=6,crop=iw*0.19:ih*0.293:iw*0.693:ih*0.06,scale=338:293'
    width,height=W,H
    if history is not None:
        # Keep the original OCR resolution and synchronize a separate view of the player.
        vf=('fps=6,split=2[a][b];[a]'+vf.split(',',1)[1]+',pad=338:360:0:0[led];'
            '[b]crop=iw*0.50:ih*0.6667:iw*0.50:ih*0.12,scale=480:360[player];'
            '[led][player]hstack=inputs=2')
        width,height=W+480,360
        history.clear()
    p=sp.Popen(['ffmpeg','-nostdin','-loglevel','error','-threads','2','-i',source,
                '-an','-vf',vf,'-pix_fmt','bgr24','-f','rawvideo','pipe:1'],
               stdin=pipe,stdout=sp.PIPE,stderr=sp.DEVNULL,bufsize=0)
    try:
        while True:
            data=bytearray()
            while len(data)<width*height*3:
                if not select.select([p.stdout],[],[],35)[0]:
                    raise TimeoutError()
                chunk=os.read(p.stdout.fileno(),width*height*3-len(data))
                if not chunk:
                    raise EOFError()
                data.extend(chunk)
            pixels=np.frombuffer(data,np.uint8).reshape(height,width,3)
            if history is not None:
                history.append(pixels[:,W:].copy())
            yield pixels[:H,:W]
    finally:
        stop_child(p)

def sessions(source, backend, history=None):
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
                for i, frame in enumerate(frames(source, name, history)):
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
    parser.add_argument('--no-photos',action='store_true',help='Disable new punch and machine photos')
    parser.add_argument('--probe',action='store_true',help='Only inspect frames and save local crop')
    parser.add_argument('--source',default=URL)
    parser.add_argument('--scan',action='store_true',help='Use the original red cluster search instead of calibrated digit positions')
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
    args.center=load_center()
    logging.info('Panel centre %s, score mode %s',args.center,'manual' if args.box else 'calibrated' if args.digits==3 and not args.scan else 'scan')
    machine = Machine()
    if not args.probe:
        lock=open(STATE/'collector.lock','w')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        db=database(STATE/'scores.db')
        threading.Thread(target=sync,args=(args.push,machine),daemon=True).start()
    history = None if args.probe or args.no_photos else deque(maxlen=1)
    camera=CameraSchedule()
    for i,frame in sessions(args.source, args.backend, history):
        if i == 0:
            detector = Punch()
            machine.reset()
            seen_led = False
            covered = False
        v,box=detect(frame,args)
        # Both views come from the same decoded video frame.
        player=history[-1] if history else None
        display_box=args.box or box
        if v and player is not None and not args.box and not args.scan and args.digits==3:
            # Treat a disagreement as a dropped sample. A lower-resolution
            # view that cannot decode the digits supplies no contrary evidence.
            check=photo_score(player,args.center,args.threshold)
            if check is not None and check!=v:
                logging.debug('LED disagreement: panel %s, player %s',v,check)
                v=None
        seen_led |= v is not None
        if i%6 == 0:
            previous=machine.state
            illuminated=panel_lit(frame,args.center)
            # Night lighting can tint the exposed panel blue like the tarp.
            covered = not (seen_led or illuminated) and tarp_visible(frame)
            now=time.time()
            # Export the new state and the matching still together.
            with machine.lock:
                machine.observe(covered, seen_led or illuminated, now)
                if player is not None and camera.observe(db,machine.state,now,player,display_box):
                    machine.publish_now.set()
            if previous!=machine.state:
                logging.info('Machine %s (panel=%s, covered=%s, LED=%s)',machine.state,illuminated,covered,v)
            seen_led = False
            if previous!='closed' and machine.state=='closed':
                detector = Punch()
        result=detector.feed(v,i/6)
        if args.probe and (i%6==0 or result):
            cv2.imwrite(str(STATE/'crop.png'),frame)
            logging.info('Machine %s LED %s box %s punch %s',machine.status(time.time())['state'],v,box,result)
        if result and not args.probe:
            now=int(time.time()*1000)
            record(db,result,now,player,display_box)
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
