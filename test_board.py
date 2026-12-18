import unittest, tempfile
from types import SimpleNamespace
from collector import *

class Tests(unittest.TestCase):
    def test_published_led_crops(self):
        import base64
        # Only the 42x24 display region from the December 18 player photos.
        for expected,png in json.loads((ROOT/'led_samples.json').read_text()).items():
            with self.subTest(score=expected):
                player=np.zeros((360,480,3),np.uint8)
                crop=cv2.imdecode(np.frombuffer(base64.b64decode(png),np.uint8),1)
                player[70:94,236:278]=crop
                self.assertEqual(photo_score(player),int(expected))

    def test_reviewed_corrections(self):
        from audit_scores import correct
        from unittest.mock import patch
        db=database(':memory:')
        for key,score,level in [('a',798,1),('b',998,1),('c',875,-1)]:
            db.execute('INSERT INTO hits VALUES(?,?,?)',(key,score,ord(key)*1000))
            db.execute('INSERT INTO captures VALUES(?,?,?)',(key,level,b'photo'))
        db.commit()
        with patch('audit_scores.read_photo',return_value=599):
            with self.assertRaises(ValueError):
                correct(db,['b:998:599','c:875:600'])
            self.assertEqual(db.execute("SELECT score FROM hits WHERE id='b'").fetchone(),(998,))
            correct(db,['b:998:599'])
            self.assertEqual(db.execute('SELECT score,historic FROM hits JOIN captures USING(id) ORDER BY at').fetchall(),
                             [(798,1),(599,-1),(875,1)])
            with self.assertRaises(ValueError):
                correct(db,['b:998:599'])

    def test_brief_false_cover(self):
        machine=Machine()
        for i in range(3):
            machine.observe(False,True,100+i)
        for i in range(29):
            machine.observe(True,False,103+i)
        self.assertEqual(machine.state,'open')
        machine.observe(True,False,132)
        self.assertEqual(machine.state,'closed')

    def test_score_gaps(self):
        for plateau,expected in [([882]*4+[None,None]+[882]*5,[882]),
                                 ([882]*4+[None]*3+[882]*5,[]),
                                 ([882]*4+[883]+[882]*5,[])]:
            p=Punch()
            values=[0]*6+plateau
            self.assertEqual([x for i,v in enumerate(values) if (x:=p.feed(v,i/6))],expected)

    def test_restore(self):
        from recover import restore
        db=database(':memory:')
        when=dt.datetime(2026,12,18,21,21,2,tzinfo=ICT)
        record(db,798,int(when.timestamp()*1000)-120000,None)
        restore(db,882,when,b'photo')
        self.assertEqual(snapshot(db,when)['today']['total'],1)
        restore(db,882,when,b'photo',True)
        with self.assertRaises(ValueError):
            restore(db,882,when,b'photo',True)
        data=snapshot(db,when)
        self.assertEqual(data['today']['total'],2)
        self.assertEqual(data['all']['rows'][0]['score'],882)
        self.assertTrue(data['today']['rows'][0]['allTimeRecord'])

    def test_record_uses_confirmation_frame_and_matching_box(self):
        from unittest.mock import patch
        import collector
        values=[0]*6+[998]*10+[75,153,290]+[414]*10
        def replay(source,backend,history):
            for i,value in enumerate(values):
                history.append(np.full((360,480,3),i,np.uint8))
                yield i,(value,(100+i,196,56,32))
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryFile() as lock, closing(database(':memory:')) as db, \
                patch.object(collector,'open',return_value=lock,create=True), \
                patch.object(collector,'database',return_value=db), \
                patch.object(collector,'STATE',Path(tmp)), \
                patch.object(collector,'PAGE',Path(tmp)), \
                patch.object(collector,'sessions',replay), \
                patch.object(collector,'detect',lambda frame,args: frame), \
                patch.object(collector,'photo_score',side_effect=lambda player,*_: 599 if int(player[0,0,0])<16 else 414), \
                patch.object(collector,'panel_lit',return_value=True), \
                patch.object(CameraSchedule,'observe',return_value=False), \
                patch.object(threading,'Thread'), patch.object(sys,'argv',['collector.py']), \
                patch.object(collector,'player_jpeg',return_value=b'new') as encode:
            collector.main()
            encode.assert_called_once()
            player,box=encode.call_args.args
            self.assertEqual(int(player[0,0,0]),len(values)-1)
            self.assertEqual(box,(100+len(values)-1,196,56,32))
            self.assertEqual(db.execute('SELECT score FROM hits').fetchall(),[(414,)])

    def test_full_size_scores(self):
        from calibrate import fit_eights, fit_zero
        # Slanted digit outlines in the 338 x 293 camera crop, clockwise
        # from top left, with a vertex at each end of the middle bar.
        outlines=[
            [(115,203),(125,202),(123,212),(121,222),(110,223),(112,213)],
            [(131,202),(141,201),(139,211),(137,221),(127,222),(129,212)],
            [(148,200),(158,199),(156,209),(154,219),(144,220),(146,210)],
        ]
        for value in (888,128,892,304,567,81):
            frame=np.zeros((H,W,3),np.uint8)
            for cell,d in zip(outlines,str(value).rjust(3)):
                if d==' ':
                    continue
                for stroke in CODES[int(d)]:
                    a,b=[(0,1),(1,2),(2,3),(3,4),(4,5),(5,0),(2,5)]['abcdefg'.index(stroke)]
                    cv2.line(frame,cell[a],cell[b],(175,210,255),4)
            self.assertEqual(read_panel(frame,DEFAULT_CENTER,165)[0],value)
            center=fit_eights(frame)
            if value==888:
                self.assertIsNotNone(center)
                self.assertEqual(read_panel(frame,center,165)[0],888)
                self.assertIsNone(fit_zero(frame))
            else:
                self.assertIsNone(center)

    def test_auto_fallback_resets_frame_index(self):
        from unittest.mock import patch, call
        with patch('collector.frames', side_effect=[TimeoutError(),iter(['first','second'])]) as start:
            with closing(sessions(URL,'auto')) as stream:
                self.assertEqual(next(stream),(0,'first'))
                self.assertEqual(next(stream),(1,'second'))
            self.assertEqual(start.call_args_list,[call(URL,'streamlink',None),call(URL,'yt-dlp',None)])

    def test_forced_backend_retries(self):
        from unittest.mock import patch, call
        with patch('collector.frames', side_effect=[EOFError(),iter(['frame'])]) as start, \
                patch('collector.time.sleep') as sleep:
            with closing(sessions(URL,'streamlink')) as stream:
                self.assertEqual(next(stream),(0,'frame'))
            self.assertEqual(start.call_args_list,[call(URL,'streamlink',None)]*2)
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
                    history=deque(maxlen=16)
                    with closing(frames(url,'streamlink',history)) as stream:
                        frame=next(stream)
                        self.assertEqual(frame.shape,(H,W,3))
                        self.assertEqual(history[0].shape,(360,480,3))
                        self.assertGreater(frame[:,:,2].mean(),200)
                finally:
                    server.shutdown()
                    thread.join()

    def test_overnight(self):
        db=database(':memory:')
        midnight=dt.datetime(2026,12,18,tzinfo=ICT)
        before=int(midnight.timestamp()*1000)-1000
        record(db,910,before,None)
        record(db,810,before+2000,np.full((360,480,3),90,np.uint8))
        data=snapshot(db,midnight.replace(hour=9,minute=59,second=59))
        self.assertEqual(data['day'],'2026-12-17')
        self.assertEqual(data['today']['total'],2)
        self.assertNotIn('photo',data['today']['rows'][0])
        self.assertIn('photo',data['today']['rows'][1])
        self.assertFalse(data['today']['rows'][1]['dailyRecord'])
        new=snapshot(db,midnight.replace(hour=10))
        self.assertEqual(new['today']['total'],0)
        self.assertEqual(new['all']['total'],2)

    def test_yunet_reference_and_cache(self):
        image=cv2.imread(str(ROOT/'web/cam.webp'))
        crop=cv2.resize(image[187:787,890:],(480,360))
        np.testing.assert_array_equal(blur_faces(crop),crop)
        self.assertIs(face_detector(),face_detector())

    def test_face_mask_and_display(self):
        from unittest.mock import patch
        image=np.random.default_rng(42).integers(0,256,(360,480,3),dtype=np.uint8)
        original=image.copy()
        box=(100,150,80,30)
        x1,y1,x2,y2=display_rect(box,480,360)
        self.assertTrue(x1<260<x2 and y1<56<y2)
        with patch('collector.face_detector') as get:
            get.return_value.detect.return_value=(1,[
                [215,10,90,100,.95], [10,10,70,70,.85], [300,300,10,10,.99]])
            out=blur_faces(image,box)
        np.testing.assert_array_equal(image,original)
        np.testing.assert_array_equal(out[y1:y2,x1:x2],image[y1:y2,x1:x2])
        np.testing.assert_array_equal(out[:,:150],image[:,:150])
        np.testing.assert_array_equal(out[280:],image[280:])
        self.assertFalse(np.array_equal(out[75:85,250:270],image[75:85,250:270]))

    def test_old_camera_refreshes_once(self):
        db=database(':memory:')
        db.execute('INSERT INTO camera VALUES(1,1000,?)',(b'old jpeg',))
        img=np.zeros((360,480,3),np.uint8)
        self.assertTrue(update_camera(db,2000,img))
        self.assertFalse(update_camera(db,3000,img))
        self.assertEqual(snapshot(db,dt.datetime.now(ICT))['camera']['capturedAt'],2000)

    def test_missing_model_skips_photo_but_keeps_score(self):
        from unittest.mock import patch
        db=database(':memory:')
        with patch('collector.face_detector',side_effect=OSError('missing')),self.assertLogs(level='ERROR'):
            record(db,900,1234567,np.zeros((360,480,3),np.uint8))
        self.assertEqual(db.execute('SELECT score FROM hits').fetchone(),(900,))
        self.assertEqual(db.execute('SELECT count(*) FROM captures').fetchone(),(0,))

    def test_hourly_camera(self):
        db=database(':memory:')
        now=dt.datetime(2026,12,18,19,0,tzinfo=ICT)
        at=int(now.timestamp()*1000)
        img=np.full((360,480,3),90,np.uint8)
        self.assertIsNone(snapshot(db,now)['camera'])
        self.assertTrue(update_camera(db,at-60000,img))
        self.assertFalse(update_camera(db,at-1,img))
        self.assertTrue(update_camera(db,at,img+80))
        self.assertFalse(update_camera(db,at+3599999,img))
        self.assertEqual(snapshot(db,now)['camera'],dict(image='camera.jpg',capturedAt=at))
        with tempfile.TemporaryDirectory() as d:
            export_photos(db,Path(d))
            self.assertGreater(cv2.imread(str(Path(d)/'camera.jpg')).mean(),160)
        self.assertEqual(db.execute('SELECT count(*) FROM camera').fetchone()[0],1)

    def test_record_photos(self):
        db=database(':memory:')
        now=dt.datetime(2026,12,18,10,0,1,tzinfo=ICT)
        at=int(now.timestamp()*1000)
        img=np.full((360,480,3),90,np.uint8)
        first=record(db,910,at-2000,img)
        second=record(db,820,at,img)
        tie=record(db,820,at+1,img)
        lower=record(db,710,at+2,img)
        data=snapshot(db,now)
        self.assertTrue(data['all']['rows'][0]['allTimeRecord'])
        self.assertFalse(data['today']['rows'][0]['allTimeRecord'])
        self.assertTrue(data['today']['rows'][0]['dailyRecord'])
        for board in ('today','all'):
            rows={r['id']:r for r in data[board]['rows']}
            for key in (tie,lower):
                self.assertEqual(rows[key]['photo'],f'captures/{key}.jpg')
                self.assertFalse(rows[key]['dailyRecord'])
                self.assertFalse(rows[key]['allTimeRecord'])
        new=record(db,960,at+3,img)
        data=snapshot(db,now)
        self.assertEqual(data['today']['rows'][0]['photo'],data['all']['rows'][0]['photo'])
        with tempfile.TemporaryDirectory() as d:
            export_photos(db,Path(d))
            self.assertEqual({p.stem for p in (Path(d)/'captures').glob('*.jpg')},{first,second,tie,lower,new})
            self.assertEqual(cv2.imread(str(Path(d)/data['today']['rows'][0]['photo'])).shape,img.shape)

    def test_machine(self):
        photo=cv2.imread(str(ROOT/'web/cam.webp'))[60:353,1234:1572]
        self.assertTrue(tarp_visible(photo))
        self.assertFalse(tarp_visible(np.full_like(photo,(180,120,70))))
        m=Machine()
        start=1700000000
        for i in range(5):
            m.observe(True,False,start+i)
        self.assertEqual(m.status(start+4)['state'],'unknown')
        m.observe(True,False,start+5)
        self.assertEqual(m.status(start+5)['state'],'closed')
        db=database(':memory:')
        now=dt.datetime.fromtimestamp(start+5,ICT)
        self.assertEqual(snapshot(db,now,m)['machine']['state'],'closed')
        for i in range(6,9):
            m.observe(True,True,start+i)
        self.assertEqual(m.status(start+8)['state'],'open')
        self.assertEqual(m.status(start+60)['state'],'unknown')
        m.reset()
        for i in range(100):
            m.observe(False,False,start+i)
        self.assertEqual(m.status(start+99)['state'],'unknown')

    def test_opening_refresh(self):
        from unittest.mock import patch
        db=database(':memory:')
        cam=CameraSchedule()
        img=np.zeros((360,480,3),np.uint8)
        def observe(state,now):
            return cam.observe(db,state,now,img,None)
        self.assertFalse(observe('closed',3601))
        self.assertFalse(observe('unknown',3602))
        self.assertTrue(observe('open',3603))
        self.assertFalse(observe('unknown',3604))
        self.assertFalse(observe('open',3605))
        self.assertEqual(db.execute('SELECT at FROM camera').fetchone()[0],3603000)
        self.assertFalse(observe('closed',3610))
        with patch('collector.player_jpeg',return_value=None):
            self.assertFalse(observe('open',3611))
        self.assertFalse(observe('open',3612))
        self.assertTrue(observe('open',3621))
        self.assertFalse(observe('open',7200))
        self.assertEqual(db.execute('SELECT at FROM camera').fetchone()[0],7200000)

    def test_middle_zero_and_legacy_alignment(self):
        from calibrate import fit_zero
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d,patch('collector.STATE',Path(d)):
            (Path(d)/'calibration.json').write_text('{"center":[134,217]}')
            self.assertEqual(load_center(),DEFAULT_CENTER)
        frame=np.zeros((H,W,3),np.uint8)
        for x,y,w,h in LAMPS:
            frame[y+6:y+18,x+5:x+18]=255
        for x,y in reversed(digit_centers(DEFAULT_CENTER)):
            test=frame.copy()
            test[y-9:y+10,x-9:x+10]=(100,100,180)
            cv2.rectangle(test,(x-5,y-5),(x+5,y+5),(230,230,255),3)
            self.assertEqual(fit_zero(test),DEFAULT_CENTER)
            self.assertEqual(read_panel(test,DEFAULT_CENTER,165)[0],0)
        self.assertEqual(panel_rect(DEFAULT_CENTER),(94,187,78,49))
        self.assertEqual(digit_centers(DEFAULT_CENTER),[(117,218),(134,217),(150,215)])

    def test_calibration(self):
        import calibrate
        from unittest.mock import patch
        from contextlib import redirect_stdout
        import io
        # A small luminous ring with a red halo, on the right of a blank display.
        frame=np.zeros((H,W,3),np.uint8)
        for x,y,w,h in LAMPS:
            frame[y+6:y+18,x+5:x+18]=255
        self.assertTrue(panel_lit(frame))
        self.assertIsNone(read_panel(frame,DEFAULT_CENTER,165)[0])
        machine=Machine()
        for i in range(3):
            machine.observe(False,panel_lit(frame),100+i)
        self.assertEqual(machine.state,'open')
        x,y=DEFAULT_CENTER
        frame[y-9:y+10,x-9:x+10]=(100,100,180)
        cv2.rectangle(frame,(x-5,y-5),(x+5,y+5),(230,230,255),3)
        self.assertEqual(calibrate.fit_zero(frame),DEFAULT_CENTER)
        self.assertEqual(read_panel(frame,DEFAULT_CENTER,165)[0],0)
        shifted=np.roll(frame,(5,-6),axis=(0,1))
        self.assertEqual(calibrate.fit_zero(shifted),(x-6,y+5))
        with tempfile.TemporaryDirectory() as d,patch.object(calibrate,'STATE',Path(d)), \
                patch('sys.argv',['calibrate.py','--apply']),redirect_stdout(io.StringIO()):
            with patch.object(calibrate,'sample',return_value=[shifted]*7):
                self.assertEqual(calibrate.main(),0)
            saved=Path(d)/'calibration.json'
            self.assertEqual(json.loads(saved.read_text())['center'],[x-6,y+5])
            with patch.object(calibrate,'sample',return_value=[np.zeros_like(frame)]*10):
                self.assertEqual(calibrate.main(),1)
            self.assertEqual(json.loads(saved.read_text())['center'],[x-6,y+5])

    def test_small_digits(self):
        punch=Punch()
        results=[]
        series=[0]*20+[128,340,525]+[892]*20
        for i,value in enumerate(series):
            frame=np.zeros((H,W,3),np.uint8)
            for (x,y),c in zip(digit_centers(DEFAULT_CENTER),str(value).rjust(3)):
                if c==' ':
                    continue
                for segment in CODES[int(c)]:
                    a,b=PROBES[ord(segment)-97]
                    u,v=(3,1) if segment in 'adg' else (1,2)
                    cv2.rectangle(frame,(x+a-u,y+b-v),(x+a+u,y+b+v),(0,0,255),-1)
            actual,_=detect(frame,SimpleNamespace(digits=3,threshold=165,box=None))
            self.assertEqual(actual,value)
            result=punch.feed(actual,i/6)
            if result:results.append(result)
        self.assertEqual(results,[892])

    def test_video(self):
        opts=SimpleNamespace(box=None,threshold=165,digits=3,scan=True)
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
    def test_git_failure_is_safe(self):
        exc=sp.CalledProcessError(128,['git','push'],stderr='Authentication failed for https://secret@github.com/')
        message=str(git_failure(exc))
        self.assertIn('git push',message)
        self.assertIn('GitHub access',message)
        self.assertNotIn('secret',message)

    def test_concurrent_pages(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            page=root/'site'
            def cmd(*args):
                return sp.check_output(['git','-c','user.name=Test','-c','user.email=test@example.org',*args],
                                       cwd=root,text=True).strip()
            cmd('init','--bare','-b','gh-pages','remote')
            cmd('clone','remote','site')
            for k,v in [('name','Test'),('email','test@example.org')]:
                cmd('-C','site','config','user.'+k,v)
            write(page,{})
            cmd('-C','site','add','scores.json')
            cmd('-C','site','commit','-m','Initial')
            cmd('-C','site','push','-u','origin','gh-pages')
            cmd('clone','remote','web')
            def web_change(path,body):
                (root/'web'/path).write_text(body)
                cmd('-C','web','add',path)
                cmd('-C','web','commit','-m','Website change')
                cmd('-C','web','push')
            web_change('index.html','Open Graph')
            write(page,{'score':900})
            cmd('-C','site','commit','-am','Previously rejected update')
            old=cmd('-C','site','rev-parse','HEAD')
            write(page,{'score':920})
            publish(page)
            cmd('-C','site','merge-base','--is-ancestor',old,'origin/gh-pages')
            self.assertEqual(cmd('-C','remote','show','gh-pages:index.html'),'Open Graph')
            self.assertEqual(json.loads(cmd('-C','remote','show','gh-pages:scores.json')),{'score':920})
            cmd('-C','web','pull','--ff-only')
            web_change('style.css','body{}')
            publish(page)
            self.assertEqual((page/'style.css').read_text(),'body{}')
            web_change('scores.json','{"score":950}')
            write(page,{'score':930})
            with self.assertRaisesRegex(PublishError,'Remote data'):
                publish(page)
            self.assertEqual(json.loads((page/'scores.json').read_text()),{'score':930})
            self.assertEqual(json.loads(cmd('-C','remote','show','gh-pages:scores.json')),{'score':950})
            self.assertFalse((page/'.git/MERGE_HEAD').exists())

    def test_publish(self):
        db=database(':memory:')
        now=dt.datetime(2026,12,18,10,0,1,tzinfo=ICT)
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
            key=record(db,980,stamp+100,np.full((360,480,3),110,np.uint8))
            update_camera(db,stamp,np.full((360,480,3),110,np.uint8))
            export_photos(db,page)
            data=snapshot(db,now)
            self.assertTrue(write(page,data))
            publish(page)
            self.assertFalse(write(page,data))
            publish(page)
            self.assertIn("camera.jpg",cmd("-C","remote","ls-tree","-r","--name-only","gh-pages"))
            self.assertIn("captures/"+key+".jpg",cmd("-C","remote","ls-tree","-r","--name-only","gh-pages"))
            self.assertEqual(json.loads(cmd('-C','remote','show','gh-pages:scores.json')),data)
            self.assertEqual(cmd('-C','remote','rev-list','--count','gh-pages').strip(),'2')
if __name__=='__main__':unittest.main()
