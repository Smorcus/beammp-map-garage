import json, os, tempfile, unittest, zipfile, threading, urllib.request, urllib.error, io, base64, time
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import app
class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.env=patch.dict(os.environ,{"ADMIN_PASSWORD":"admin-unique-123","FAMILY_PASSWORD":"family-unique-123"})
        self.env.start()
        self.patch=patch.multiple(app,ROOT=self.root/"res",DATA=self.root/"data",ACTIVE=self.root/"res/Client",PARKED=self.root/"res/MapManagerDisabled",DEMO=True)
        self.patch.start();app.CACHE.clear();app.SESSIONS.clear();app.ATTEMPTS.clear();app.JOB=None;app.STATE_CACHE=None
        app.Mock.config={"Map":app.path_for("west_coast_usa"),"CustomMap":""};app.Mock.state=20;app.init()
        self.add("vehicle.zip","vehicles/car/info.json")
        self.add("other-map.zip","levels/other/info.json")
    def tearDown(self):
        self.patch.stop();self.env.stop();self.tmp.cleanup()
    def add(self,name,entry):
        with zipfile.ZipFile(app.ACTIVE/name,"w") as z:z.writestr(entry,'{"title":"Other Map"}')
    def test_catalog_and_switch(self):
        maps,mods=app.catalog()
        self.assertEqual(len(maps),17)
        app.switch("/levels/demo_circuit/info.json","admin")
        self.assertEqual(app.Mock.config["Map"],"{{CustomMap}}")
        self.assertEqual(app.Mock.config["CustomMap"],"/levels/demo_circuit/info.json")
        self.assertTrue((app.ACTIVE/"demo-map.zip").exists())
        self.assertTrue((app.PARKED/"other-map.zip").exists())
        self.assertTrue((app.ACTIVE/"vehicle.zip").exists())
        self.assertFalse((app.DATA/"transaction.json").exists())
        app.switch(app.path_for("italy"),"family")
        self.assertTrue((app.PARKED/"demo-map.zip").exists())
    def test_profile_and_rollback(self):
        mid="/levels/demo_circuit/info.json"
        app.atomic(app.DATA/"profiles.json",{mid:[]})
        a=app.Mock()
        original=a.set
        def fail(node,value):
            if value==mid:raise app.Error("simulated failure")
            original(node,value)
        a.set=fail
        with patch.object(app,"amp",return_value=a):
            with self.assertRaisesRegex(app.Error,"restored"):app.switch(mid,"admin")
        self.assertTrue((app.ACTIVE/"vehicle.zip").exists())
        self.assertTrue((app.PARKED/"demo-map.zip").exists())
        self.assertEqual(a.status(),20)
        self.assertEqual(a.get("Map"),app.path_for("west_coast_usa"))
    def test_unsafe_zip(self):
        p=app.PARKED/"bad.zip"
        with zipfile.ZipFile(p,"w") as z:z.writestr("../oops","x")
        with self.assertRaisesRegex(app.Error,"Unsafe"):app.inspect_zip(p)
    def test_transition_blocks(self):
        app.Mock.state=40
        with self.assertRaisesRegex(app.Error,"transitioning"):app.switch(app.path_for("italy"),"family")
        self.assertFalse((app.DATA/"transaction.json").exists())
    def test_http_roles(self):
        srv=ThreadingHTTPServer(("127.0.0.1",0),app.Handler);t=threading.Thread(target=srv.serve_forever,daemon=True);t.start()
        base="http://127.0.0.1:"+str(srv.server_port)
        def req(path,data=None,cookie=None):
            headers={"X-Map-Manager":"1","Content-Type":"application/json"}
            if cookie:headers["Cookie"]=cookie
            r=urllib.request.Request(base+path,None if data is None else json.dumps(data).encode(),headers)
            return urllib.request.urlopen(r,timeout=3)
        def finish(path,data,cookie):
            with req(path,data,cookie) as r:
                self.assertEqual(r.status,202)
                job=json.load(r)["operation"]["id"]
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                with req("/api/progress",cookie=cookie) as r:result=json.load(r)["operation"]
                self.assertEqual(result["id"],job)
                if not result["active"]:
                    self.assertTrue(result["ok"],result)
                    return
                time.sleep(.01)
            self.fail("Background operation did not complete")
        try:
            with self.assertRaises(urllib.error.HTTPError) as e:req("/api/state")
            self.assertEqual(e.exception.code,401)
            with req("/api/login",{"user":"family","password":"family-unique-123"}) as r:cookie=r.headers["Set-Cookie"].split(";")[0]
            with req("/api/state",cookie=cookie) as r:self.assertEqual(json.load(r)["role"],"family")
            with req("/api/state",cookie=cookie) as r:
                self.assertIn("vehicle.zip",[m["name"] for m in json.load(r)["mods"]])
            with req("/api/profile",{"map":app.path_for("italy"),"mods":[]},cookie) as r:
                self.assertTrue(json.load(r)["ok"])
            self.assertEqual(app.profiles()[app.path_for("italy")],[])
            for data in ({"map":app.path_for("italy"),"mods":[],"apply":True},
                         {"map":app.path_for("italy"),"mods":["../unknown.zip"]},
                         {"map":"invalid","mods":[]}):
                with self.assertRaises(urllib.error.HTTPError) as e:req("/api/profile",data,cookie)
                self.assertEqual(e.exception.code,400)
            finish("/api/profile",{"map":app.path_for("italy"),"mods":[],"apply":True,"confirm":True},cookie)
            self.assertTrue((app.PARKED/"vehicle.zip").exists())
            finish("/api/profile",{"map":app.path_for("italy"),"mods":["vehicle.zip"],"apply":True,"confirm":True},cookie)
            self.assertTrue((app.ACTIVE/"vehicle.zip").exists())
            for endpoint in ("/api/upload","/api/recover"):
                with self.assertRaises(urllib.error.HTTPError) as e:req(endpoint,{},cookie)
                self.assertEqual(e.exception.code,403)
            finish("/api/switch",{"map":app.path_for("italy"),"confirm":True},cookie)
            with req("/api/login",{"user":"admin","password":"admin-unique-123"}) as r:admin=r.headers["Set-Cookie"].split(";")[0]
            buf=io.BytesIO()
            img=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jR9sAAAAASUVORK5CYII=")
            with zipfile.ZipFile(buf,"w") as z:
                z.writestr("levels/test_upload/info.json",json.dumps({"title":"Uploaded Map","previews":["preview.png"]}))
                z.writestr("levels/test_upload/preview.png",img)
            headers={"X-Map-Manager":"1","Cookie":admin,"X-Filename":"test-upload.zip","Content-Type":"application/zip"}
            with urllib.request.urlopen(urllib.request.Request(base+"/api/upload",buf.getvalue(),headers)) as r:self.assertEqual(json.load(r)["maps"],1)
            self.assertTrue((app.PARKED/"test-upload.zip").exists())
            with req("/api/preview?id=%2Flevels%2Ftest_upload%2Finfo.json",cookie=admin) as r:self.assertEqual(r.read(),img)
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(base+"/api/upload",buf.getvalue(),headers))
            self.assertEqual(e.exception.code,400)

        finally:srv.shutdown();srv.server_close();t.join()
    def test_background_timeout_keeps_login_and_progress_responsive(self):
        srv=ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
        base="http://127.0.0.1:"+str(srv.server_port)
        entered,release=threading.Event(),threading.Event()
        fake=app.Mock()
        def stop():app.Mock.state=40
        fake.stop=stop
        original_wait=app.wait_state
        def wait(a,target):
            if target==0:
                entered.set()
                if not release.wait(5):raise app.Error("Test operation was not released")
                raise app.Error("Simulated shutdown timeout")
            return original_wait(a,target)
        def request(path,data=None,cookie=None):
            headers={"X-Map-Manager":"1","Content-Type":"application/json"}
            if cookie:headers["Cookie"]=cookie
            req=urllib.request.Request(base+"/api/"+path,None if data is None else json.dumps(data).encode(),headers)
            with urllib.request.urlopen(req,timeout=2) as r:
                return r.status,json.load(r),r.headers.get("Set-Cookie")
        def login(role):
            return request("login",{"user":role,"password":role+"-unique-123"})[2].split(";")[0]
        def finished(cookie,jid):
            for _ in range(200):
                job=request("progress",cookie=cookie)[1]["operation"]
                self.assertEqual(job["id"],jid)
                if not job["active"]:return job
                time.sleep(.01)
            self.fail("Job did not complete")
        try:
            with patch.object(app,"amp",return_value=fake),patch.object(app,"wait_state",side_effect=wait):
                family=login("family")
                self.assertTrue(request("state",cookie=family)[1]["status"]["verified"])
                code,data,_=request("switch",{"map":app.path_for("italy"),"confirm":True},family)
                self.assertEqual(code,202);self.assertTrue(entered.wait(2))
                self.assertTrue((app.DATA/"transaction.json").is_file())
                # Previous code blocked both of these requests behind the switch.
                admin=login("admin")
                stale=request("state",cookie=admin)[1]
                self.assertTrue(stale["busy"]);self.assertFalse(stale["status"]["verified"])
                self.assertEqual(stale["status"]["current"],app.path_for("west_coast_usa"))
                job=request("progress",cookie=admin)[1]["operation"]
                self.assertEqual(job["phase"],"Shutdown");self.assertTrue(job["active"])
                for endpoint,payload in (("switch",{"map":app.path_for("utah"),"confirm":True}),("profile",{"map":app.path_for("italy"),"mods":[]}),("recover",{})):
                    with self.assertRaises(urllib.error.HTTPError) as exc:request(endpoint,payload,admin)
                    self.assertEqual(exc.exception.code,409)
                with self.assertRaises(urllib.error.HTTPError) as exc:request("recover",{},family)
                self.assertEqual(exc.exception.code,403)
                self.assertTrue((app.ACTIVE/"other-map.zip").exists())
                self.assertEqual(fake.get("Map"),app.path_for("west_coast_usa"))
                release.set()
                job=finished(admin,data["operation"]["id"]);self.assertFalse(job["ok"])
                self.assertTrue((app.DATA/"transaction.json").is_file())
                self.assertFalse(request("state",cookie=family)[1]["busy"])
                app.Mock.state=0
                code,data,_=request("recover",{},admin);self.assertEqual(code,202)
                self.assertTrue(finished(admin,data["operation"]["id"])["ok"])
                self.assertFalse((app.DATA/"transaction.json").exists())
                self.assertEqual(fake.status(),20);self.assertEqual(fake.get("Map"),app.path_for("west_coast_usa"))
                self.assertTrue((app.ACTIVE/"other-map.zip").exists())
        finally:
            release.set()
            srv.shutdown();srv.server_close();thread.join()

    def test_amp_wire_contract(self):
        calls=[];config={"Meta.GenericModule.Map":app.path_for("italy"),"Meta.GenericModule.CustomMap":None}
        class Fake(BaseHTTPRequestHandler):
            def do_POST(self):
                data=json.loads(self.rfile.read(int(self.headers["Content-Length"])));method=self.path.split("/")[-1];calls.append((method,data))
                if method=="Login":result={"success":True,"sessionID":"test-session"}
                elif data.get("SESSIONID")!="test-session":result={"Status":False}
                elif method=="GetSettingsSpec":result={k:{} for k in config}
                elif method=="GetConfig":result={"Node":data["node"],"ReadOnly":False,"CurrentValue":config[data["node"]]}
                elif method=="SetConfig":config[data["node"]]=data["value"];result={"Status":True}
                elif method=="GetStatus":result={"State":20}
                elif method=="GetUpdates":result={"ConsoleEntries":[]}
                elif method=="Kill":result=None
                elif method=="Denied":result={"Title":"Unauthorized Access","Message":"Denied"}
                elif method in ("Start","Stop"):result={"Status":True}
                else:result={"Status":False}
                self.send_response(200);self.end_headers();self.wfile.write(json.dumps(result).encode())
            def log_message(self,*a):pass
        srv=ThreadingHTTPServer(("127.0.0.1",0),Fake);t=threading.Thread(target=srv.serve_forever,daemon=True);t.start()
        try:
            with patch.dict(os.environ,{"AMP_URL":"http://127.0.0.1:"+str(srv.server_port),"AMP_USERNAME":"test","AMP_PASSWORD":"test","AMP_MAP_NODE":"Meta.GenericModule.Map","AMP_CUSTOM_MAP_NODE":"Meta.GenericModule.CustomMap"}):
                a=app.AMP();nodes=a.settings()
                self.assertEqual(a.get(nodes[1]),"")
                a.set(nodes[0],app.path_for("utah"));self.assertEqual(a.status(),20);a.stop();a.start()
                self.assertEqual(a.call("GetUpdates"),{"ConsoleEntries":[]})
                self.assertIsNone(a.call("Kill"))
                with self.assertRaisesRegex(app.Error,"rejected"):a.call("Denied")
                self.assertEqual([c[0] for c in calls],["Login","GetConfig","GetConfig","GetConfig","SetConfig","GetConfig","GetStatus","Stop","Start","GetUpdates","Kill","Denied"])
        finally:srv.shutdown();srv.server_close();t.join()
    def test_demo_invalid_password_does_not_poison_directory(self):
        root=self.root/"fresh-demo"
        with patch.multiple(app,ROOT=root,ACTIVE=root/"Client",PARKED=root/"MapManagerDisabled"), patch.dict(os.environ,{"ADMIN_PASSWORD":"too-short"}):
            with self.assertRaises(app.Error):app.init()
            self.assertFalse(root.exists())
        with patch.multiple(app,ROOT=root,ACTIVE=root/"Client",PARKED=root/"MapManagerDisabled"):
            app.init()
            self.assertTrue((root/".map-manager-demo").is_file())
            app.init()

    def test_directory_and_archive_safety(self):
        target=app.ACTIVE/"outside.zip"
        target.symlink_to(self.root/"missing.zip")
        with self.assertRaisesRegex(app.Error,"Non-regular ZIP"):app.archives()
        target.unlink()
        p=app.PARKED/"duplicate.zip"
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore",UserWarning)
            with zipfile.ZipFile(p,"w") as z:
                z.writestr("same.txt","1")
                z.writestr("same.txt","2")
        with self.assertRaisesRegex(app.Error,"Duplicate archive"):app.inspect_zip(p)

    def test_shutdown_workaround(self):
        from datetime import datetime, timezone
        for scenario,expected in (("fresh",1),("stale",0),("missing",0),("disabled",0),("naturally_stopped",0),("no_permission",0),("kill_not_effective",1),("wrong_source",0)):
            with self.subTest(scenario=scenario):
                class Fake(app.AMP):
                    def __init__(self):
                        self.state=20; self.clock=0; self.kills=0
                    def status(self):
                        if self.state==40 and self.clock>=(2 if scenario=="naturally_stopped" else 602):
                            self.state=0
                        return self.state
                    def stop(self):self.state=40
                    def sleep(self,n):self.clock+=n
                    def call(self,method,**args):
                        if method=="Kill":
                            self.kills+=1
                            if scenario!="kill_not_effective":self.state=0
                            return None
                        if scenario=="no_permission":raise app.Error("Denied")
                        if self.state!=40 or scenario=="missing":return {"ConsoleEntries":[]}
                        stamp="2000-01-01T00:00:00Z" if scenario=="stale" else datetime.now(timezone.utc).isoformat()
                        return {"ConsoleEntries":[{"Timestamp":stamp,"Source":"Chat" if scenario=="wrong_source" else "Console","Type":"Console","Contents":line} for line in ("[INFO] gracefully shutting down","[INFO] Shutdown.")]}
                fake=Fake()
                with patch.dict(os.environ,{"AMP_SHUTDOWN_WORKAROUND":"0" if scenario=="disabled" else "1","AMP_WAIT_SECONDS":"180"}), patch.object(app.time,"monotonic",lambda:fake.clock), patch.object(app.time,"sleep",fake.sleep):
                    app.safe_stop(fake)
                self.assertEqual(fake.kills,expected)
                self.assertEqual(fake.status(),0)
                if expected and scenario!="kill_not_effective":self.assertGreaterEqual(fake.clock,10)

if __name__=="__main__":unittest.main()
