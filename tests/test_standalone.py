import os, tempfile, threading, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
import app
from standalone import Controller, ControlError, LocalServer, DockerControl, SystemdControl, rpc

class FakeBackend:
    identity='docker:fake-test'
    state=20
    def status(self):return self.state
    def stop(self):self.state=0
    def start(self):self.state=20

class StandaloneTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name);self.resources=self.root/'Resources'
        self.active=self.resources/'Client';self.active.mkdir(parents=True)
        self.config=self.root/'ServerConfig.toml'
        self.original=b'[General]\r\nAuthKey = "test-secret"\r\nMap = \'/levels/italy/info.json\' # keep\r\nResourceFolder = "Resources"\r\n[Other]\r\nMap = "unchanged"\r\n'
        self.config.write_bytes(self.original);self.config.chmod(0o640)
        self.b=FakeBackend();self.c=Controller(self.b,self.root)
        self.sock=self.root/'controller.sock'; self.srv=None; self.transport_patch=None
        try:self.srv=LocalServer(self.sock,self.c)
        except PermissionError:
            # This sandbox prohibits AF_UNIX. CI additionally exercises the real socket.
            self.transport_patch=patch('standalone.rpc',side_effect=lambda path,req:self.c.handle(req));self.transport_patch.start()
        if self.srv:
            self.thread=threading.Thread(target=self.srv.serve_forever,daemon=True);self.thread.start()
        self.env=patch.dict(os.environ,{'SERVER_BACKEND':'standalone','CONTROL_SOCKET':str(self.sock),'ADMIN_PASSWORD':'admin-test-long-password'});self.env.start()
        self.patch=patch.multiple(app,DEMO=False,ROOT=self.resources,ACTIVE=self.active,PARKED=self.resources/'MapManagerDisabled',DATA=self.root/'data');self.patch.start()
        app.init();app.CACHE.clear()
        with zipfile.ZipFile(self.active/'test.zip','w') as z:z.writestr('levels/testmap/info.json','{"title":"test map"}')
    def tearDown(self):
        self.patch.stop();self.env.stop()
        if self.srv:self.srv.shutdown();self.srv.server_close();self.thread.join()
        if self.transport_patch:self.transport_patch.stop()
        self.temp.cleanup()
    def request(self,req):
        return rpc(self.sock,req) if self.srv else self.c.handle(req)
    def test_real_socket_and_custom_stock_transaction(self):
        a=app.amp();self.assertEqual(a.settings(),('General.Map',))
        self.assertEqual(a.status(),20)
        self.assertNotIn('test-secret',str(self.request({'op':'inspect'})))
        app.switch('/levels/testmap/info.json','family')
        self.assertEqual(a.get('General.Map'),'/levels/testmap/info.json')
        self.assertEqual(self.config.read_bytes(),self.original.replace(b"'/levels/italy/info.json'",b'"/levels/testmap/info.json"'))
        self.assertEqual(self.config.stat().st_mode & 0o777,0o640)
        self.assertEqual(a.status(),20)
        app.switch('/levels/utah/info.json','family')
        self.assertTrue((app.PARKED/'test.zip').exists())
        self.assertFalse((app.DATA/'transaction.json').exists())
    def test_fail_closed(self):
        for req in ({'op':'exec'},{'op':'start','target':'another'},{'op':'set_map','map':'../../bad'},{'op':'set_map','map':'/levels/utah/info.json'}):
            with self.assertRaises(ControlError):self.request(req)
        self.assertEqual(self.config.read_bytes(),self.original)
        with patch.object(app,'ROOT',self.root):
            with self.assertRaisesRegex(app.Error,'same Resources'):app.amp().settings()
    def test_rollback(self):
        original=self.c.set_map
        def fail(value):
            if value=='/levels/testmap/info.json':raise ControlError('Simulated failure')
            return original(value)
        with patch.object(self.c,'set_map',side_effect=fail):
            with self.assertRaisesRegex(app.Error,'restored'):app.switch('/levels/testmap/info.json','family')
        self.assertEqual(self.b.state,20);self.assertEqual(self.config.read_bytes(),self.original)
        self.assertTrue((self.active/'test.zip').exists());self.assertFalse((app.DATA/'transaction.json').exists())
    def test_journal_identity(self):
        a=app.amp();a.settings()
        with self.assertRaisesRegex(app.Error,'target mismatch'):app.restore(a,{'backend':'standalone','identity':'wrong'})
    def test_config_rejects_resource_override_and_multiline(self):
        self.config.write_bytes(self.original.replace(b'"Resources"',b'"wrong"'))
        with self.assertRaises(ControlError):self.c.read()
        self.config.write_bytes(self.original.replace(b"'/levels/italy/info.json'",b"'''\n/levels/italy/info.json'''"))
        self.b.state=0
        with self.assertRaises(ControlError):self.c.set_map('/levels/utah/info.json')

class DockerContract(unittest.TestCase):
    def test_docker_fixed_target_and_no_force(self):
        identity='a'*64;calls=[]
        info={'Id':identity,'Config':{'WorkingDir':'/game','Env':[]},'Mounts':[{'Source':'/host/game','Destination':'/game','Type':'bind','RW':True}],'State':{'Status':'running','Running':True,'Pid':123}}
        def request(self,method,path,timeout=15):
            calls.append((method,path,timeout))
            if path=='/version':return {'ApiVersion':'1.55','MinAPIVersion':'1.44'}
            if path.endswith('/stop?t=-1'):info['State']={'Status':'exited','Running':False,'Pid':0};return None
            if path.endswith('/start'):info['State']={'Status':'running','Running':True,'Pid':123};return None
            return info
        with patch.object(DockerControl,'request',request):
            b=DockerControl('beammp','/host/game','/game')
            self.assertEqual(b.api,'/v1.44');self.assertEqual(b.status(),20)
            b.stop();b.worker.join(2);self.assertEqual(b.status(),0)
            self.assertIn(('POST','/containers/'+identity+'/stop?t=-1',None),calls)
            b.start();self.assertEqual(b.status(),20)
            info['Config']['Env']=['BEAMMP_MAP=/levels/utah/info.json']
            with self.assertRaisesRegex(ControlError,'overrides'):b.status()
            info['Config']['Env']=[];info['Mounts'][0]['Source']='/wrong'
            with self.assertRaisesRegex(ControlError,'expected'):b.status()
    def test_ich777_opt_in(self):
        ident='b'*64;calls=[];processes=[['42','BeamMP-Server']]
        info={'Id':ident,'Config':{'Image':'ghcr.io/ich777/beamng-mp-server','WorkingDir':'','Entrypoint':['/opt/scripts/start.sh'],'Cmd':None,'Env':['DATA_DIR=/beamngmp','GAME_PARAMS=','ENABLE_WEBMANAGER=true']},'Mounts':[{'Source':'/host/game','Destination':'/beamngmp','Type':'bind','RW':True}],'State':{'Status':'running','Running':True,'Pid':123}}
        def request(self,method,path,timeout=15):
            calls.append((method,path,timeout))
            if path=='/version':return {'ApiVersion':'1.55','MinAPIVersion':'1.44'}
            if '/top?' in path:return {'Titles':['PID','COMMAND'],'Processes':processes}
            if '/stop?' in path:info['State']={'Status':'exited','Running':False,'Pid':0};return None
            return info
        with patch.object(DockerControl,'request',request):
            with self.assertRaisesRegex(ControlError,'working directory'):DockerControl('beammp','/host/game','/beamngmp')
            b=DockerControl('beammp','/host/game','/beamngmp',profile='ich777')
            self.assertEqual(b.status(),20)
            processes[:]=[['41','tail']]
            self.assertEqual(b.status(),10)
            processes[:]=[['42','BeamMP-Server']]
            info['Config']['Env'][1]='GAME_PARAMS=--unknown'
            with self.assertRaisesRegex(ControlError,'GAME_PARAMS'):b.status()
            info['Config']['Env'][1]='GAME_PARAMS='
            info['Config']['Image']='other/image'
            with self.assertRaisesRegex(ControlError,'image'):b.status()
            info['Config']['Image']='ghcr.io/ich777/beamng-mp-server'
            b.stop();b.worker.join(2);self.assertEqual(b.status(),0)
            self.assertIn(('POST','/containers/'+ident+'/stop?t=-1&signal=SIGTERM',None),calls)
    def test_systemd_contract(self):
        props='Id=beammp.service\nLoadState=loaded\nWorkingDirectory=/game\nSendSIGKILL=no\nKillMode=control-group\nTimeoutStopUSec=infinity\nType=exec\nActiveState=inactive\nMainPID=0\nControlPID=0\n'
        with patch.object(SystemdControl,'run',return_value=props) as run:
            b=SystemdControl('beammp.service','/game');self.assertEqual(b.status(),0)
            b.start();run.assert_called_with('start','--no-block')
            run.return_value=props.replace('SendSIGKILL=no','SendSIGKILL=yes')
            with self.assertRaises(ControlError):b.status()

class ShutdownFallbackTests(unittest.TestCase):
    """The exact shutdown observed on Boonana; simulate time, never kill a process."""
    def lines(self,stamp="2026-12-31T22:58:27.100000000Z"):
        prefix="[31/12/26 17:58:26] [INFO] "
        lines=["> exit",prefix+"gracefully shutting down",
               prefix+"please wait while all subsystems are shutting down..."]
        lines += [prefix+f"Subsystem {i}/9 shutting down" for i in range(1,10)]
        lines += [prefix+"If this takes too long, you can press Ctrl+C repeatedly to force a shutdown.",prefix+"Shutdown."]
        return "\n".join(stamp+" "+line for line in lines)+"\n"

    def test_timestamp_and_stream_parsing(self):
        from standalone import docker_log_stamp,log_text,shutdown_marker
        fresh=self.lines()
        stamp=docker_log_stamp(fresh.splitlines()[0])[0]
        start=stamp-1;now=stamp+1
        self.assertEqual(shutdown_marker(fresh,start,now),(stamp,"[31/12/26 17:58:26] [INFO] Shutdown."))
        self.assertIsNone(shutdown_marker(fresh,stamp,now))  # same nanosecond isn't fresh
        self.assertIsNone(shutdown_marker(fresh,start,stamp-1))  # future clock
        self.assertIsNone(shutdown_marker(fresh.replace("> exit","[CHAT] > exit"),start,now))
        self.assertIsNone(shutdown_marker(fresh.replace("Subsystem 4/9 shutting down","Subsystem 5/9 shutting down"),start,now))
        self.assertIsNone(shutdown_marker(fresh.replace("Shutdown.","Shutdown pending"),start,now))
        self.assertIsNone(shutdown_marker(fresh.replace("[INFO] Shutdown.","[CHAT] Shutdown."),start,now))
        self.assertIsNone(shutdown_marker(fresh+fresh.splitlines()[0]+"\n",start,now))  # later exit supersedes marker
        self.assertIsNone(shutdown_marker(fresh+fresh.splitlines()[1].replace("gracefully shutting down","BeamMP Server v3.9.3")+"\n",start,now))
        payload=fresh.encode()
        def frame(p,stream=1):return bytes([stream,0,0,0])+len(p).to_bytes(4,"big")+p
        self.assertEqual(log_text(frame(payload[:13])+frame(b"ignore",2)+frame(payload[13:]),False),fresh)
        self.assertEqual(log_text(payload,True),fresh)
        with self.assertRaises(ControlError):log_text(frame(payload)[:-1],False)

    def test_fallback_requires_current_identity_and_full_grace(self):
        from standalone import DockerControl
        for scenario,expected in (("fresh",1),("missing",0),("changed_pid",0),("changed_at_recheck",0),("natural_exit",0),("deadline",0),("marker_lost",0),("unreadable",0),("kill_error",1)):
            with self.subTest(scenario=scenario):
                b=object.__new__(DockerControl);b.id="a"*64;b.stop_detail=None
                signature=("2026-12-31T22:55:11Z",10,"42")
                clock=[0];kills=[];checks=[0]
                class Pending:
                    def is_alive(self):return not (scenario=="natural_exit" and clock[0]>=58) and not kills
                def sig():
                    checks[0]+=1
                    if scenario=="changed_pid" and clock[0]>=20:return (*signature[:2],"43")
                    if scenario=="changed_at_recheck" and clock[0]>=60 and checks[0]>31:return (*signature[:2],"43")
                    return signature
                def marker(start):
                    if scenario=="unreadable":raise OSError("logs unavailable")
                    if scenario=="missing" or scenario=="marker_lost" and clock[0]>=58:return None
                    return 123
                def req(method,path):
                    self.assertEqual((method,path),("POST","/containers/"+b.id+"/kill?signal=SIGKILL"))
                    kills.append(clock[0])
                    if scenario=="kill_error":raise ControlError("kill failed")
                with patch.object(b,"signature",side_effect=sig),patch.object(b,"fresh_marker",side_effect=marker),patch.object(b,"request",side_effect=req),patch("standalone.time.monotonic",side_effect=lambda:clock[0]),patch("standalone.time.sleep",side_effect=lambda n:clock.__setitem__(0,clock[0]+n)):
                    b.monitor_shutdown(Pending(),signature,0,60 if scenario=="deadline" else 120)
                self.assertEqual(len(kills),expected)
                if expected:self.assertGreaterEqual(kills[0],60)

    def test_server_log_cursor_rejects_replay_rotation_and_truncation(self):
        from standalone import LogCursor
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"Server.log"
            fresh="\n".join(line.split(" ",1)[1] for line in self.lines().splitlines())+"\n"
            p.write_text(fresh)
            with LogCursor(p) as cursor:
                self.assertIsNone(cursor.marker()) # old sequence, even if Docker replays it
                with p.open("a") as f:f.write(fresh)
                self.assertEqual(cursor.marker()[1],"[31/12/26 17:58:26] [INFO] Shutdown.")
                p.write_text("short")
                with self.assertRaises(ControlError):cursor.marker()
                p.unlink();p.write_text(fresh*2)
                with self.assertRaises(ControlError):cursor.marker()
            with self.assertRaises(ControlError):cursor.marker() # closed baseline cannot be reused
            p.unlink();p.symlink_to(Path(d)/"missing")
            with self.assertRaises(OSError):LogCursor(p)
    def test_opt_in_restricted_to_ich777(self):
        with self.assertRaisesRegex(ControlError,"only supported"):
            DockerControl("beammp","/host/game","/game",shutdown_fallback=True)
