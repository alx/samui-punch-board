"""Recover a verified missing record from a full stream screenshot."""
import argparse
from contextlib import closing
import datetime as dt
from pathlib import Path
import sqlite3
import uuid

import cv2
from calibrate import crop_image
from collector import (STATE, DEFAULT_CENTER, ICT, player_jpeg, read_panel,
                       session_start)


def restore(db,score,when,jpeg,apply=False):
    at=int(when.timestamp()*1000)
    start=int(session_start(when).timestamp()*1000)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM hits WHERE score=? AND at BETWEEN ? AND ?',
                      (score,at-60000,at+60000)).fetchone():
            raise ValueError('Already recorded within one minute')
        if db.execute('SELECT 1 FROM hits WHERE at BETWEEN ? AND ? AND score>=?',
                      (start,at,score)).fetchone():
            raise ValueError('Not a daily record at that time')
        historic=not db.execute('SELECT 1 FROM hits WHERE at<=? AND score>=?',
                                (at,score)).fetchone()
        if apply:
            key=str(uuid.uuid4())
            db.execute('INSERT INTO hits VALUES(?,?,?)',(key,score,at))
            db.execute('INSERT INTO captures VALUES(?,?,?)',(key,int(historic),jpeg))


def capture(path,expected):
    frame=cv2.imread(str(path))
    if frame is None:
        raise ValueError('Cannot read image')
    h,w=frame.shape[:2]
    if abs(w/h-16/9)>.04:
        raise ValueError('Use a full 16:9 screenshot')
    score,box=read_panel(crop_image(path),DEFAULT_CENTER,165)
    if not score or score!=expected:
        raise ValueError(f'Expected {expected}, read {score}')
    player=cv2.resize(frame[round(.12*h):round(.7867*h),round(.5*w):],(480,360))
    jpeg=player_jpeg(player,box)
    if not jpeg:
        raise ValueError('Failed to encode photo')
    return jpeg


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image',type=Path)
    parser.add_argument('score',type=int)
    parser.add_argument('time',help='Thai local time YYYY-MM-DD HH:MM:SS')
    parser.add_argument('--apply',action='store_true',help='save score and photo for public sync')
    args=parser.parse_args()
    try:
        when=dt.datetime.strptime(args.time,'%Y-%m-%d %H:%M:%S').replace(tzinfo=ICT)
        if when>dt.datetime.now(ICT):
            raise ValueError('Future timestamp')
        jpeg=capture(args.image,args.score)
        with closing(sqlite3.connect((STATE/'scores.db').as_uri()+'?mode=rw',uri=True)) as db:
            restore(db,args.score,when,jpeg,args.apply)
        print('Saved' if args.apply else 'Preview only',args.score,when)
    except (ValueError,sqlite3.Error,OSError,cv2.error) as error:
        parser.error(str(error))
