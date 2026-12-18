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
                       align_zero, panel_rect, score_points, digit_centers, frames, led_core, panel_lit, read_aligned, read_panel, tarp_visible)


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


def fit_eights(frame):
    """Align the three eights using all 21 strokes and six dim interior gaps."""
    green=frame[:,:,1].astype(np.float32)
    light=cv2.blur(green,(3,3))
    mask=led_core(frame,165)
    if mask[187:236,94:172].sum()<180:
        return None
    best=None
    for cx in range(144,157):
        for cy in range(208,223):
            center=(cx,cy)
            points=score_points(center)
            strokes=[light[y,x] for cell in points for x,y in cell]
            gaps=[light[(cell[a][1]+cell[b][1])//2,(cell[a][0]+cell[b][0])//2]
                  for cell in points for a,b in ((1,5),(2,4))]
            if min(strokes)<165 or min(strokes)-max(gaps)<10:
                continue
            if read_aligned(frame,center,165)[0]!=888:
                continue
            quality=float(np.mean(strokes)-np.mean(gaps)+.25*min(strokes))
            if best is None or quality>best[0]:
                best=quality,center
    return best[1] if best else None


def preview(frame,center):
    out=frame.copy()
    for x,y,w,h in LAMPS:
        x+=center[0]-149
        y+=center[1]-215
        cv2.rectangle(out,(x,y),(x+w,y+h),(255,200,0),1)
    x,y,w,h=panel_rect(center)
    cv2.rectangle(out,(x,y),(x+w-1,y+h-1),(0,255,255),1)
    enlarged=cv2.resize(out,None,fx=3,fy=3,interpolation=cv2.INTER_NEAREST)
    for cell in score_points(center):
        for x,y in cell:
            cv2.circle(enlarged,(x*3+1,y*3+1),4,(0,65,0),2)
            cv2.circle(enlarged,(x*3+1,y*3+1),4,(0,255,0),1)
    if read_panel(frame,center,165)[0]==0:
        for x,y in digit_centers(center):
            for u,v in PROBES:
                cv2.circle(enlarged,((x+u)*3+1,(y+v)*3+1),2,(0,165,255),1)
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
    parser.add_argument('--reference',choices=('0','888'),default='0',help='known value visible on the machine')
    parser.add_argument('--apply',action='store_true',help='save only after verified reference detection')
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
        center=fit_eights(frame) if args.reference=='888' else fit_zero(frame)
        if center:
            votes[center]+=1
            if best is None or votes[center]>=votes[best[0]]:
                best=(center,frame.copy())
        lit=center or panel_lit(frame) or read_panel(frame,DEFAULT_CENTER,165)[0] is not None
        observations['lit' if lit else 'covered' if tarp_visible(frame) else 'unclear']+=1
    if frame is None:
        raise ValueError("No video frames")
    center,example=best or (DEFAULT_CENTER,frame)
    count=sum(n for (x,y),n in votes.items() if abs(center[0]-x)<=1 and abs(center[1]-y)<=1)
    valid=count>=(1 if args.image else 5) and count>=sum(votes.values())*.8
    output=STATE/'calibration.png'
    if not cv2.imwrite(str(output),preview(example,center)):
        raise OSError('Could not write preview')
    print(f'Panel samples {dict(observations)} | matching {args.reference} samples {count} | preview {output}')
    if not valid:
        print(f'No reliable match. Calibration unchanged. Retry while the machine displays {args.reference}.')
        return 1
    print(f'Open panel, LED {args.reference}, right digit centre {center}, score box {read_panel(example,center,165)[1]}')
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
