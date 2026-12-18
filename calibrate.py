#!/usr/bin/env python3
"""Headless panel calibration. Never records scores, writes Git or restarts services."""
import argparse
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import cv2
import numpy as np
from collector import (DEFAULT_CENTER, H, LAMPS, PROBES, STATE, URL, W,
                       align_zero, panel_rect, digit_centers, frames, led_core, panel_lit, read_panel, tarp_visible)


def crop_image(path):
    frame=cv2.imread(str(path))
    if frame is None:
        raise ValueError(f'Cannot read {path}')
    h,w=frame.shape[:2]
    if (w,h)==(W,H):
        return frame
    if abs(w/h-16/9)>.04:
        raise ValueError('Provide a 338x293 crop or a full 16:9 video frame.')
    x,y=round(w*.693),round(h*.06)
    return cv2.resize(frame[y:y+round(h*.293),x:x+round(w*.19)],(W,H))


def fit_zero(frame):
    """Recognize one idle zero without assuming it is the units digit."""
    mask=led_core(frame,165).astype(np.uint8)
    left,top,width,height=panel_rect(DEFAULT_CENTER)
    stats=cv2.connectedComponentsWithStats(mask[top:top+height,left:left+width])[2][1:]
    for x,y,w,h,area in stats:
        if not (10<=w<=19 and 10<=h<=20 and .33<area/(w*h)<.89):
            continue
        cx,cy=int(x+w//2+left),int(y+h//2+top)
        anchor=align_zero(cx,cy)
        if not anchor or mask[cy-2:cy+2,cx-2:cx+2].mean()>.2:
            continue
        if any(mask[v-7:v+8,u-7:u+8].sum()>10
               for u,v in digit_centers(anchor) if u!=cx):
            continue
        if panel_lit(frame,anchor) and read_panel(frame,anchor,165)[0]==0:
            return anchor
    return None


def preview(frame,center):
    out=frame.copy()
    for x,y,w,h in LAMPS:
        x+=center[0]-149
        y+=center[1]-215
        cv2.rectangle(out,(x,y),(x+w,y+h),(255,200,0),1)
    x,y,w,h=panel_rect(center)
    cv2.rectangle(out,(x,y),(x+w-1,y+h-1),(0,255,255),1)
    enlarged=cv2.resize(out,None,fx=3,fy=3,interpolation=cv2.INTER_NEAREST)
    for x,y in digit_centers(center):
        cv2.ellipse(enlarged,(x*3+1,y*3+1),(23,31),10,0,360,(0,180,255),1)
        for u,v in PROBES:
            cv2.circle(enlarged,((x+u)*3+1,(y+v)*3+1),3,(0,255,0),1)
    return enlarged


def sample(args):
    if args.image:
        yield crop_image(args.image)
        return
    with closing(frames(URL,args.backend)) as source:
        for i,frame in enumerate(source):
            if i%3==0:
                yield frame
            if i+1>=args.seconds*6:
                return


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',type=Path,help='full screenshot or collector crop instead of live video')
    parser.add_argument('--seconds',type=int,default=10,choices=range(3,121),metavar='3-120')
    parser.add_argument('--backend',choices=['streamlink','yt-dlp'],default='streamlink')
    parser.add_argument('--apply',action='store_true',help='save only after verified idle-zero detection')
    parser.add_argument('--reset',action='store_true',help='remove custom alignment and restore defaults')
    args=parser.parse_args()
    path=STATE/'calibration.json'
    if args.reset:
        if args.apply or args.image:
            parser.error('Use --reset alone')
        path.unlink(missing_ok=True)
        print('Restored default calibration. Restart the collector.')
        return 0
    STATE.mkdir(exist_ok=True)
    votes=Counter()
    observations=Counter()
    best=None
    frame=None
    for frame in sample(args):
        center=fit_zero(frame)
        if center:
            votes[center]+=1
            if best is None or votes[center]>=votes[best[0]]:
                best=(center,frame.copy())
        observations['lit' if panel_lit(frame,center or DEFAULT_CENTER) else 'covered' if tarp_visible(frame) else 'unclear']+=1
    if frame is None:
        raise ValueError("No video frames")
    center,example=best or (DEFAULT_CENTER,frame)
    count=sum(n for (x,y),n in votes.items() if abs(center[0]-x)<=1 and abs(center[1]-y)<=1)
    valid=count>=(1 if args.image else 5) and count>=sum(votes.values())*.8
    output=STATE/'calibration.png'
    if not cv2.imwrite(str(output),preview(example,center)):
        raise OSError('Could not write preview')
    print(f'Panel samples {dict(observations)} | matching idle zeros {count} | preview {output}')
    if not valid:
        print('No reliable idle zero. Calibration unchanged. Retry while the machine displays 0.')
        return 1
    print(f'Open panel, LED 0, right digit centre {center}, score box {read_panel(example,center,165)[1]}')
    if args.apply:
        with tempfile.NamedTemporaryFile('w',dir=STATE,delete=False) as tmp:
            json.dump({'version':2,'center':center},tmp)
        os.replace(tmp.name,path)
        print('Saved calibration. Restart punch-board. Manual --box or --digits 4 overrides score alignment.')
    else:
        print('Preview only. Use --apply to save.')
    return 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,EOFError,subprocess.SubprocessError,IndexError,cv2.error) as exc:
        sys.exit(f'Calibration failed ({type(exc).__name__}). Check the input or try --backend yt-dlp.')
