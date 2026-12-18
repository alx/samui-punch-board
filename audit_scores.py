"""Review stored punch photos. Writes only explicitly requested corrections."""
import argparse
from contextlib import closing
import datetime as dt
import sqlite3

import cv2
import numpy as np
from collector import ICT, STATE, photo_score, session_start


def read_photo(jpeg):
    if not jpeg:
        return None
    return photo_score(cv2.imdecode(np.frombuffer(jpeg,np.uint8),cv2.IMREAD_COLOR))


def audit(db):
    for key,score,at,jpeg in db.execute(
            'SELECT id,score,at,jpeg FROM hits JOIN captures USING(id) ORDER BY at'):
        result=read_photo(jpeg)
        if result!=score:
            when=dt.datetime.fromtimestamp(at/1000,ICT)
            print(f'{when:%Y-%m-%d %H:%M:%S} ICT  {score} -> {result if result else "unclear"}  captures/{key}.jpg')


def correct(db,changes):
    with db:
        db.execute('BEGIN IMMEDIATE')
        for change in changes:
            key,old,new=change.split(':')
            old,new=int(old),int(new)
            row=db.execute('SELECT jpeg FROM hits JOIN captures USING(id) WHERE id=? AND score=?',
                           (key,old)).fetchone()
            if not row or new<=0 or read_photo(row[0])!=new:
                raise ValueError(f'Score or photo mismatch for {key}. No changes saved.')
            db.execute('UPDATE hits SET score=? WHERE id=?',(new,key))
        # Rebuild record flags in chronological order across 10am session boundaries.
        best=daily=0
        day=None
        for key,score,at in db.execute('SELECT id,score,at FROM hits ORDER BY at,rowid'):
            start=session_start(dt.datetime.fromtimestamp(at/1000,ICT))
            if start!=day:
                day,daily=start,0
            level=1 if score>best else 0 if score>daily else -1
            db.execute('UPDATE captures SET historic=? WHERE id=? AND historic!=?',(level,key,level))
            daily,best=max(daily,score),max(best,score)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fix',action='append',metavar='UUID:OLD:NEW',
                        help='apply a reviewed correction, repeat for multiple scores')
    args=parser.parse_args()
    try:
        uri=(STATE/'scores.db').as_uri()+('?mode=rw' if args.fix else '?mode=ro')
        with closing(sqlite3.connect(uri)) as db:
            if args.fix:
                correct(db,args.fix)
                print('Updated',len(args.fix),'scores. The collector will publish the changes.')
            else:
                audit(db)
    except (ValueError,sqlite3.Error,cv2.error) as error:
        parser.error(str(error))
