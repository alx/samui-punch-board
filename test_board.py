import unittest, tempfile
from types import SimpleNamespace
from collector import *

class Tests(unittest.TestCase):
    def test_auto_fallback_resets_frame_index(self):
        from unittest.mock import patch, call
        with patch('collector.frames', side_effect=[TimeoutError(),iter(['first','second'])]) as start:
            with closing(sessions(URL,'auto')) as stream:
                self.assertEqual(next(stream),(0,'first'))
                self.assertEqual(next(stream),(1,'second'))
            self.assertEqual(start.call_args_list,[call(URL,'streamlink'),call(URL,'yt-dlp')])

    def test_forced_backend_retries(self):
        from unittest.mock import patch, call
        with patch('collector.frames', side_effect=[EOFError(),iter(['frame'])]) as start, \
                patch('collector.time.sleep') as sleep:
            with closing(sessions(URL,'streamlink')) as stream:
                self.assertEqual(next(stream),(0,'frame'))
            self.assertEqual(start.call_args_list,[call(URL,'streamlink')]*2)
            sleep.assert_called_once_with(5)

    def test_streamlink_pipe(self):
        # Exercise the actual Streamlink API and FFmpeg without contacting YouTube.
        from functools import partial
        from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
        with tempfile.TemporaryDirectory() as directory:
            sp.run(['ffmpeg','-loglevel','error','-f','lavfi','-i','color=red:s=640x360:r=12',
                    '-t','3','-c:v','mpeg2video','-g','12','-hls_time','1','-f','hls','test.m3u8'],
                   cwd=directory,check=True)
            handler=partial(SimpleHTTPRequestHandler,directory=directory)
            with ThreadingHTTPServer(('127.0.0.1',0),handler) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    url=f'hls://http://127.0.0.1:{server.server_port}/test.m3u8'
                    with closing(frames(url,'streamlink')) as stream:
                        frame=next(stream)
                        self.assertEqual(frame.shape,(H,W,3))
                        self.assertGreater(frame[:,:,2].mean(),200)
                finally:
                    server.shutdown()
                    thread.join()

    def test_video(self):
        opts=SimpleNamespace(box=None,threshold=165,digits=3)
        frame=cv2.imread(str(ROOT/'web/cam.webp'))
        crop=frame[60:353,1234:1572]
        self.assertIsNone(detect(crop,opts)[0])
        with tempfile.TemporaryDirectory() as d:
            clip=d+'/demo.avi'
            out=cv2.VideoWriter(clip,cv2.VideoWriter_fourcc(*'MJPG'),6,(1780,1000))
            for score,duration in [(None,6),(888,16),(0,7),(250,2),(456,2),(892,20)]:
                f=frame[:1000].copy()
                if score is not None:
                    for i,c in enumerate('%03d'%score):
                        for seg in CODES[int(c)]:
                            x,y=POINTS[ord(seg)-97]
                            a,b=(12,3) if seg in 'adg' else (3,10)
                            x+=1330+32*i
                            y+=200
                            cv2.rectangle(f,(x-a,y-b),(x+a,y+b),(0,0,255),-1)
                for _ in range(duration):
                    out.write(f)
            out.release()
            p=Punch()
            results=[]
            try:
                for i,f in enumerate(frames(clip)):
                    v,_=detect(f,opts)
                    hit=p.feed(v,i/6)
                    if hit:results.append(hit)
            except EOFError:pass
            self.assertEqual(results,[892])
    def test_rearm(self):
        p=Punch()
        values=[914]*20+[0]*6+[810]*35+[None]*20+[810]*20+[0]*6+[810]*20
        self.assertEqual([x for i,v in enumerate(values) if (x:=p.feed(v,i/6))],[810,810])
    def test_publish(self):
        db=database(':memory:')
        now=dt.datetime(2026,12,18,0,0,1,tzinfo=ICT)
        stamp=int(now.timestamp()*1000)
        db.executemany('INSERT INTO hits VALUES(?,?,?)',[('a',950,stamp-2000),('b',810,stamp),('c',888,stamp)])
        data=snapshot(db,now)
        self.assertEqual([v['score'] for v in data['today']['rows']],[888,810])
        self.assertEqual(data['all']['rows'][0]['score'],950)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            page=root/'site'
            def cmd(*args):
                return sp.check_output(['git',*args],cwd=root,text=True)
            cmd('init','--bare','-b','gh-pages','remote')
            cmd('clone','remote','site')
            for k,v in [('name','Test'),('email','test@example.org')]:
                cmd('-C','site','config','user.'+k,v)
            write(page,{})
            cmd('-C','site','add','scores.json')
            cmd('-C','site','commit','-m','Initial')
            cmd('-C','site','push','-u','origin','gh-pages')
            self.assertTrue(write(page,data))
            publish(page)
            self.assertFalse(write(page,data))
            publish(page)
            self.assertEqual(json.loads(cmd('-C','remote','show','gh-pages:scores.json')),data)
            self.assertEqual(cmd('-C','remote','rev-list','--count','gh-pages').strip(),'2')
if __name__=='__main__':unittest.main()
