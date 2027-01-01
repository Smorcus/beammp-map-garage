"""Single-process, LAN-oriented BeamMP map manager; Python 3.12+."""
import os, json, re, time, secrets, hmac, hashlib, threading, zipfile, shutil, tempfile, logging
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from urllib.parse import urlsplit, parse_qs

ROOT=Path(os.getenv("RESOURCES_DIR","/resources"))
DATA=Path(os.getenv("DATA_DIR","/data"))
ACTIVE=ROOT/"Client"
PARKED=ROOT/"MapManagerDisabled"
STATIC=Path(__file__).parent/"static"
STOCK=dict(zip("automation_test_track derby driver_training east_coast_usa gridmap_v2 hirochi_raceway industrial italy johnson_valley jungle_rock_island small_island smallgrid utah west_coast_usa".split(),
["Automation Test Track","Derby","Driver Training","East Coast USA","Gridmap V2","Hirochi Raceway","Industrial","Italy","Johnson Valley","Jungle Rock Island","Small Island","Smallgrid","Utah","West Coast USA"]))
TEMPLATE_STOCK=set(STOCK)
STOCK["snowy_mountain"]="Snowy Mountain"
DEMO=os.getenv("DEMO_MODE","1")=="1"
LIMIT=int(os.getenv("MAX_UPLOAD_MB","4096"))*1024*1024
# Only one transaction/catalog mutation at a time. A plain Lock can be
# acquired by the HTTP admission handler and released by the job worker.
LOCK=threading.Lock()
SESSION_LOCK=threading.Lock()
META_LOCK=threading.Lock()
JOB=None
STATE_CACHE=None
SESSIONS={}
ATTEMPTS={}
MAP_RE=re.compile(r"^/levels/([A-Za-z0-9_. -]+)/info\.json$")
ZIP_RE=re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. ()-]{0,180}\.zip$",re.I)
log=logging.getLogger("map-manager")
class Error(Exception): pass
class Busy(Error): pass

def claim():
    if (operation() or {}).get("active") or not LOCK.acquire(timeout=0.5):raise Busy("Garage busy; wait for the current operation or refresh")

def operation():
    with META_LOCK:return dict(JOB) if JOB else None

def phase(message):
    with META_LOCK:
        if JOB and JOB["active"]:JOB["phase"]=message

def start_job_locked(fn,label):
    """Caller has claimed LOCK. On success the worker owns its release."""
    global JOB
    with META_LOCK:
        JOB={"id":secrets.token_hex(12),"active":True,"phase":label,"ok":None,"message":None}
        accepted=dict(JOB)
    def run():
        ok,message=False,"Operation interrupted"
        try:
            fn()
            ok,message=True,"Done."
        except Exception as e:
            ok,message=False,str(e)[:400] or "Operation failed"
            log.warning("Background operation failed: %s",type(e).__name__)
        finally:
            # Publish completion and release admission together.
            with META_LOCK:
                JOB.update(active=False,ok=ok,message=message,phase="Complete" if ok else "Failed")
                LOCK.release()
    try:threading.Thread(target=run,daemon=True).start()
    except Exception:
        with META_LOCK:JOB.update(active=False,ok=False,message="Could not start operation",phase="Failed")
        raise
    return {"accepted":True,"operation":accepted}

def state_snapshot(role):
    global STATE_CACHE
    if LOCK.acquire(blocking=False):
        try:
            maps,mods=catalog()
            try:
                a=amp(); nodes=a.settings(); st=a.status(); cur=current(a,nodes)
                if not check_map(cur):raise Error("Unexpected current map value")
                status={"state":st,"current":cur,"verified":True}
            except Exception as e:status={"verified":False,"error":str(e)[:300]}
            snapshot={"demo":DEMO,"backend":mode(),"maps":maps,"mods":mods,"profiles":profiles(),"status":status}
            with META_LOCK:
                STATE_CACHE=snapshot
                job=dict(JOB) if JOB else None
            return dict(snapshot,role=role,pending=(DATA/"transaction.json").exists(),busy=False,operation=job)
        finally:LOCK.release()
    # Do not consult ZIPs or the backend while a transaction may move files.
    # The last consistent catalog remains browsable, and is explicitly stale.
    with META_LOCK:
        cached=STATE_CACHE or {"demo":DEMO,"backend":mode(),"maps":[],"mods":[],"profiles":{},"status":{}}
        job=dict(JOB) if JOB else None
        status=dict(cached["status"],verified=False,error="Last known configuration; operation in progress")
        return dict(cached,role=role,status=status,pending=(DATA/"transaction.json").exists(),busy=True,operation=job)

def atomic(path,obj):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".write-")
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(obj,f,indent=2); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
def load(path,default):
    return json.loads(path.read_text()) if path.exists() else default
def path_for(name): return "/levels/"+name+"/info.json"
def check_map(p):
    m=MAP_RE.fullmatch(p) if isinstance(p,str) else None
    return bool(m and m[1] not in (".",".."))
def audit(msg):
    try:
        with (DATA/"audit.log").open("a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S UTC",time.gmtime())+" "+msg.replace("\n"," ").replace("\r"," ")+"\n")
    except OSError:
        log.warning("Could not write audit log")
def inspect_zip(path):
    maps=[]
    with zipfile.ZipFile(path) as z:
        entries=z.infolist()
        if len(entries)>200000: raise Error("Too many ZIP entries")
        names={i.filename:i for i in entries}
        if len(names)!=len(entries): raise Error("Duplicate archive entries")
        for n,i in names.items():
            if n.startswith("/") or "\\" in n or ".." in n.split("/") or re.match(r"^[A-Za-z]:",n) or (i.external_attr>>16)&0o170000==0o120000:
                raise Error("Unsafe archive entry")
            if i.flag_bits & 1: raise Error("Encrypted archive")
        for n,i in names.items():
            if not re.fullmatch(r"levels/[^/]+/info\.json",n) or not check_map("/"+n): continue
            if i.file_size>1024*1024: raise Error("Map metadata too large")
            try: info=json.loads(z.read(i).decode("utf-8-sig"))
            except (ValueError,UnicodeError): info={}
            if not isinstance(info,dict): info={}
            folder=n.split("/")[1]; title=info.get("title",folder.replace("_"," ").title())
            if not isinstance(title,str): title=folder
            prefix="levels/"+folder+"/"
            candidates=info.get("previews",[])
            if not isinstance(candidates,list): candidates=[]
            candidates=[x for x in candidates if isinstance(x,str)]
            candidates=[x.lstrip("/") if x.lstrip("/").startswith(prefix) else prefix+x for x in candidates]
            candidates += [x for x in names if x.startswith(prefix) and "preview" in x.lower()]
            preview=next((x for x in candidates if x in names and x.startswith(prefix) and names[x].file_size<=8*1024*1024 and x.lower().endswith((".jpg",".jpeg",".png",".webp"))),None)
            maps.append({"id":"/"+n,"title":title[:120],"kind":"Custom","archive":path.name,"preview":preview})
    return maps
def archives():
    result={}
    for root in (ACTIVE,PARKED):
        for p in sorted(root.iterdir()):
            if p.suffix.lower()!=".zip": continue
            if p.is_symlink() or not p.is_file(): raise Error("Non-regular ZIP: "+p.name)
            if p.name.casefold() in {n.casefold() for n in result}: raise Error("Duplicate ZIP in active and disabled directories: "+p.name)
            result[p.name]=p
    return result
CACHE={}
def catalog():
    mods=[]; maps={path_for(k):{"id":path_for(k),"title":v,"kind":"Official","archive":None,"preview":None} for k,v in STOCK.items()}
    stock_dir=os.getenv("STOCK_LEVELS_DIR","")
    if stock_dir:
        for p in Path(stock_dir).glob("*.zip"):
            try:
                for m in inspect_zip(p):
                    m.update(kind="Official",archive=None,stockzip=p.name); maps[m["id"]]=m
            except Exception: continue
    for name,p in archives().items():
        err=None
        try:
            s=p.stat(); key=(str(p),s.st_size,s.st_mtime_ns)
            if key not in CACHE:
                if len(CACHE)>1024: CACHE.clear()
                CACHE[key]=inspect_zip(p)
            found=CACHE[key]
        except Exception as e: found=[]; err=str(e)[:180]
        mods.append({"name":name,"active":p.parent==ACTIVE,"bytes":p.stat().st_size,"maps":[m["id"] for m in found],"error":err})
        for m in found:
            if m["id"] in maps:
                maps[m["id"]]["conflict"]=True
            else: maps[m["id"]]=dict(m)
    return list(maps.values()),mods
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*a,**kw): return None
class AMP:
    def __init__(self):
        self.url=os.environ["AMP_URL"].rstrip("/")
        u=urlsplit(self.url)
        if u.scheme not in ("http","https") or not u.hostname or u.username or u.password or u.query or u.fragment: raise Error("Invalid AMP_URL")
        self.sid=None; self.opener=build_opener(NoRedirect())
    def raw(self,method,args):
        headers={"Content-Type":"application/json","Accept":"application/json"}
        if self.sid: headers["Authorization"]="Bearer "+self.sid
        req=Request(self.url+"/API/Core/"+method,json.dumps(args).encode(),headers,method="POST")
        try:
            with self.opener.open(req,timeout=15) as r: data=json.loads(r.read(8*1024*1024))
        except Exception as e: raise Error("AMP "+method+" request failed: "+type(e).__name__) from None
        if isinstance(data,dict) and (data.get("Status") is False or data.get("status") is False or data.get("success") is False or ("Title" in data and "Message" in data) or data.get("error")): raise Error("AMP rejected "+method)
        return data
    def login(self):
        d=self.raw("Login",{"username":os.environ["AMP_USERNAME"],"password":os.getenv("AMP_PASSWORD",""),"token":os.getenv("AMP_TOKEN",""),"rememberMe":False})
        if not isinstance(d,dict) or not d.get("success") or not d.get("sessionID"): raise Error("AMP login unsuccessful")
        self.sid=d["sessionID"]
    def call(self,method,**args):
        if not self.sid: self.login()
        return self.raw(method,dict(args,SESSIONID=self.sid))
    def settings(self):
        overrides=(os.getenv("AMP_MAP_NODE"),os.getenv("AMP_CUSTOM_MAP_NODE"))
        if all(overrides):
            for node,suffix in zip(overrides,("Map","CustomMap")):
                d=self.call("GetConfig",node=node)
                if node.split(".")[-1]!=suffix or not isinstance(d,dict) or d.get("Node")!=node or d.get("ReadOnly") is not False or "CurrentValue" not in d:
                    raise Error("Cannot validate AMP setting: "+node)
            return overrides
        spec=self.call("GetSettingsSpec")
        if not isinstance(spec,dict): raise Error("Unexpected AMP settings spec")
        def node(suffix,override):
            if override:
                if override not in spec or override.split(".")[-1].lower()!=suffix.lower(): raise Error("Configured AMP node absent from live spec: "+override)
                return override
            matches=[k for k in spec if k.split(".")[-1].lower()==suffix.lower()]
            if len(matches)!=1: raise Error("Cannot uniquely discover "+suffix+"; set AMP_"+("CUSTOM_MAP" if suffix=="CustomMap" else "MAP")+"_NODE using live spec")
            return matches[0]
        nodes=node("Map",os.getenv("AMP_MAP_NODE")),node("CustomMap",os.getenv("AMP_CUSTOM_MAP_NODE"))
        for n in nodes:
            d=self.call("GetConfig",node=n)
            if isinstance(d,dict) and "CurrentValue" in d and (d.get("Node")!=n or d.get("ReadOnly") is not False):
                raise Error("Cannot validate AMP setting: "+n)
        return nodes
    def get(self,node):
        d=self.call("GetConfig",node=node)
        if isinstance(d,dict):
            if "CurrentValue" in d:
                if d.get("Node")!=node: raise Error("Unexpected AMP config node")
                d=d["CurrentValue"]
                if d is None and node.endswith(".CustomMap"): d=""
            else:
                d=d.get("Value",d.get("value",d.get("Result",d.get("result"))))
        if not isinstance(d,str): raise Error("Unexpected AMP GetConfig value")
        return d
    def set(self,node,value):
        self.call("SetConfig",node=node,value=value)
        if self.get(node)!=value: raise Error("AMP setting readback mismatch")
    def status(self):
        d=self.call("GetStatus")
        if not isinstance(d,dict) or "State" not in d: raise Error("Unexpected AMP status")
        state=d["State"]; state={"Stopped":0,"Ready":20}.get(state,state)
        if type(state) is not int: raise Error("Unknown AMP state")
        return state
    def stop(self): self.call("Stop")
    def start(self): self.call("Start")
class Mock:
    config={"Map":path_for("west_coast_usa"),"CustomMap":""}
    state=20
    def settings(self): return "Map","CustomMap"
    def get(self,node): return self.config[node]
    def set(self,node,value): self.config[node]=value
    def status(self): return type(self).state
    def stop(self): type(self).state=0
    def start(self): type(self).state=20
class Standalone:
    def __init__(self):
        from standalone import rpc
        self.rpc=rpc
        self.sock=os.getenv("CONTROL_SOCKET","/control/garage.sock")
        self.identity=None
    def call(self,op,**args):
        try:return self.rpc(self.sock,dict(op=op,**args))
        except Exception as e:
            from standalone import ControlError
            raise Error(str(e) if isinstance(e,ControlError) else "Standalone controller unavailable") from None
    def inspect(self):
        d=self.call("inspect")
        st=ROOT.stat()
        if d.get("resource_inode")!=[st.st_dev,st.st_ino]:
            raise Error("Controller and dashboard are not using the same Resources directory")
        identity=d.get("identity")
        if not isinstance(identity,str) or (self.identity and self.identity!=identity):
            raise Error("Standalone target identity changed")
        self.identity=identity
        if type(d.get("state")) is not int or not check_map(d.get("map")):
            raise Error("Unexpected standalone status")
        return d
    def settings(self):
        self.inspect()
        return ("General.Map",)
    def get(self,node):
        if node!="General.Map":raise Error("Unknown standalone setting")
        return self.inspect()["map"]
    def set(self,node,value):
        if node!="General.Map" or not check_map(value):raise Error("Invalid standalone map")
        self.inspect()
        self.call("set_map",map=value)
        if self.get(node)!=value:raise Error("Standalone map readback mismatch")
    def status(self):return self.inspect()["state"]
    def stop(self):self.inspect();self.call("stop")
    def start(self):self.inspect();self.call("start")
def mode():
    if DEMO:return "demo"
    value=os.getenv("SERVER_BACKEND","amp").lower()
    if value not in ("amp","standalone"):raise Error("Invalid SERVER_BACKEND")
    return value
def amp():
    return Mock() if DEMO else Standalone() if mode()=="standalone" else AMP()
def wait_state(a,target):
    end=time.monotonic()+int(os.getenv("STANDALONE_WAIT_SECONDS","660") if isinstance(a,Standalone) else os.getenv("AMP_WAIT_SECONDS","180"))
    last=None
    while time.monotonic()<end:
        if isinstance(a,Standalone):
            info=a.inspect();s=info["state"]
            if target==0 and s==40 and isinstance(info.get("detail"),str):phase(info["detail"][:200])
        else:s=a.status()
        if s!=last:
            log.info("Server state: %s (waiting for %s)",s,target)
            last=s
        if s==target:return
        if s==100: raise Error("Server reports failed state")
        time.sleep(2)
    raise Error("Server did not reach expected state before timeout; inspect server before recovery")

def safe_stop(a):
    from datetime import datetime, timezone, timedelta

    if not isinstance(a, AMP):
        a.stop()
        wait_state(a,0)
        return

    state=a.status()
    if state==0:
        return
    if state!=20:
        raise Error("Server is not ready for shutdown")

    monitor=os.getenv("AMP_SHUTDOWN_WORKAROUND","0")=="1"

    if monitor:
        try:
            a.call("GetUpdates")
        except Exception:
            monitor=False
            log.warning("Shutdown console monitoring unavailable")

    started=datetime.now(timezone.utc)
    a.stop()

    end=time.monotonic()+max(660,int(os.getenv("AMP_WAIT_SECONDS","180")))
    graceful=None
    finished=None
    kill_attempted=False
    last=None

    while time.monotonic()<end:
        state=a.status()

        if state!=last:
            log.info("AMP state: %s (waiting for 0)",state)
            last=state

        if state==0:
            return
        if state==100:
            raise Error("AMP reports failed state")

        if monitor and not kill_attempted:
            try:
                updates=a.call("GetUpdates")

                for entry in updates.get("ConsoleEntries",[]):
                    if entry.get("Source")!="Console" or entry.get("Type")!="Console":
                        continue

                    try:
                        stamp=datetime.fromisoformat(
                            entry["Timestamp"].replace("Z","+00:00")
                        )
                        if stamp<started or stamp>datetime.now(timezone.utc)+timedelta(seconds=5):
                            continue
                    except (KeyError,ValueError,TypeError):
                        continue

                    line=entry.get("Contents","").strip()

                    if line=="[INFO] gracefully shutting down":
                        graceful=stamp

                    if (graceful is not None and stamp>=graceful
                        and line in ("[INFO] Shutdown.","Shutdown.")
                        and finished is None):
                        finished=time.monotonic()
                        log.info("BeamMP graceful shutdown marker detected")

            except Exception:
                monitor=False
                log.warning("Console monitoring failed; waiting normally")

            if (monitor and finished is not None
                and time.monotonic()-finished>=10
                and a.status()==40):

                kill_attempted=True
                log.warning("BeamMP stuck after shutdown; invoking AMP Kill")

                try:
                    a.call("Kill")
                except Exception:
                    log.warning("AMP Kill response failed; checking state")

        time.sleep(2)

    raise Error("AMP did not confirm shutdown")

def current(a,nodes):
    v=a.get(nodes[0])
    if len(nodes)==1:return v
    c=a.get(nodes[1])
    return c if v=="{{CustomMap}}" else v
def profiles(): return load(DATA/"profiles.json",{})
def move_to(name,active):
    p=archives()[name]; dest=(ACTIVE if active else PARKED)/name
    if p==dest:return
    if os.path.lexists(dest): raise Error("Refusing to overwrite "+name)
    os.rename(p,dest)
def desired(mapid,maps,mods):
    m=next((m for m in maps if m["id"]==mapid),None)
    if not m or m.get("conflict"): raise Error("Map not found or conflicting map ID")
    p=profiles().get(mapid)
    if p is None: want={x["name"] for x in mods if x["active"] and not x["maps"]}
    else: want=set(p)
    if m["archive"]: want.add(m["archive"])
    valid={x["name"] for x in mods if not x["error"]}
    if not want<=valid: raise Error("Profile contains missing or invalid ZIPs")
    return m,want
def restore(a,j):
    if isinstance(a,Standalone) and (j.get("backend")!="standalone" or j.get("identity")!=a.inspect()["identity"]):
        raise Error("Standalone transaction target mismatch")
    if not isinstance(a,Standalone) and j.get("backend")=="standalone":
        raise Error("Cannot recover standalone transaction through AMP")
    phase("Recovery: verifying server is stopped")
    s=a.status()
    if s==20: safe_stop(a)
    elif s!=0: raise Error("Cannot safely restore while server is transitioning")
    if a.status()!=0: raise Error("Server no longer stopped")
    phase("Recovery: restoring map and mod locations")
    for name,active in j["files"].items(): move_to(name,active)
    if len(j["nodes"])==2:a.set(j["nodes"][1],j["old"][1])
    a.set(j["nodes"][0],j["old"][0])
    if j["running"]:
        phase("Recovery: starting previous server"); a.start(); wait_state(a,20)
    (DATA/"transaction.json").unlink()
def switch(mapid,actor):
    if (DATA/"transaction.json").exists(): raise Error("Pending transaction; administrator recovery required")
    maps,mods=catalog(); m,want=desired(mapid,maps,mods)
    if any(x["error"] and x["active"] for x in mods): raise Error("Invalid active ZIP; resolve it before switching")
    a=amp(); nodes=a.settings(); state=a.status()
    if state not in (0,20): raise Error("Server is transitioning; try again later")
    old=[a.get(n) for n in nodes]
    if not check_map(old[1] if len(old)==2 and old[0]=="{{CustomMap}}" else old[0]): raise Error("Current map setting is unexpected; check server configuration")
    j={"nodes":nodes,"old":old,"running":state==20,"files":{x["name"]:x["active"] for x in mods}}
    if isinstance(a,Standalone):j.update(backend="standalone",identity=a.identity)
    atomic(DATA/"transaction.json",j)
    try:
        stage="Shutdown"
        phase(stage); log.info("SWITCH: %s",stage)
        if state==20: safe_stop(a)
        if a.status()!=0: raise Error("Server no longer stopped")
        stage="Mod placement"
        phase(stage); log.info("SWITCH: %s",stage)
        for name in j["files"]: move_to(name,name in want)
        stage="Map configuration"
        phase(stage); log.info("SWITCH: %s",stage)
        if len(nodes)==1:a.set(nodes[0],mapid)
        elif m["kind"]=="Custom" or mapid.split("/")[2] not in TEMPLATE_STOCK:
            a.set(nodes[1],mapid); a.set(nodes[0],"{{CustomMap}}")
        else: a.set(nodes[0],mapid)
        if current(a,nodes)!=mapid: raise Error("Map readback failed")
        stage="Startup"
        phase(stage); log.info("SWITCH: %s",stage)
        a.start(); wait_state(a,20)
        (DATA/"transaction.json").unlink()
        audit(actor+" switched to "+mapid)
    except Exception as e:
        log.warning("SWITCH FAILED at %s: %s",stage,str(e)[:400])
        phase("Switch failed; attempting rollback")
        try: restore(a,j); audit(actor+" switch rolled back")
        except Exception: raise Error("Switch failed; automatic rollback incomplete. Use administrator recovery after the server stabilizes.") from None
        raise Error("Switch failed; previous map and ZIP state restored: "+str(e)) from None
def init():
    mode()
    admin=os.getenv("ADMIN_PASSWORD","")
    family=os.getenv("FAMILY_PASSWORD","")
    if len(admin)<12 or admin.startswith("replace-with-") or (family and (len(family)<12 or family==admin or family.startswith("replace-with-"))):
        raise Error("Set distinct passwords of at least 12 characters")
    for p in (ROOT,DATA,ACTIVE,PARKED):
        if p.is_symlink(): raise Error("Symlink directories are not supported")
    if ROOT.resolve()==DATA.resolve() or ROOT.resolve() in DATA.resolve().parents or DATA.resolve() in ROOT.resolve().parents:
        raise Error("Resources and manager data must be separate directories")
    marker=ROOT/".map-manager-demo"
    if marker.is_symlink(): raise Error("Invalid demo marker")
    if DEMO and ROOT.exists() and any(ROOT.iterdir()) and not marker.is_file():
        raise Error("Demo mode requires an empty, dedicated Resources directory")
    if not DEMO and os.path.lexists(marker):
        raise Error("Do not use demo Resources in live mode")
    if not DEMO and not ACTIVE.is_dir():
        raise Error("Mount the real BeamMP Resources directory; Client is missing")
    if DEMO:
        ROOT.mkdir(parents=True,exist_ok=True)
        marker.touch()
    for p in (DATA,ACTIVE,PARKED):
        p.mkdir(parents=True,exist_ok=True)
    if ACTIVE.stat().st_dev!=PARKED.stat().st_dev:
        raise Error("Active and disabled folders must be on same filesystem")
    if DEMO and not (PARKED/"demo-map.zip").exists() and not (ACTIVE/"demo-map.zip").exists():
        with zipfile.ZipFile(PARKED/"demo-map.zip","w") as z: z.writestr("levels/demo_circuit/info.json",json.dumps({"title":"Demo Circuit"}))
def token_role(handler):
    try:
        cookie=SimpleCookie(handler.headers.get("Cookie","")); token=cookie["bm_session"].value
        with SESSION_LOCK:
            s=SESSIONS.get(token)
            if s and s[1]>time.time(): return s[0]
    except Exception: pass
    return None
class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup(); self.connection.settimeout(120)
    def log_message(self,fmt,*args): log.info("%s %s",self.client_address[0],fmt%args)
    def reply(self,code,body,ctype="application/json",headers=None):
        if not isinstance(body,bytes): body=json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type",ctype); self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store"); self.send_header("X-Content-Type-Options","nosniff"); self.send_header("X-Frame-Options","DENY")
        self.send_header("Content-Security-Policy","default-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        for k,v in (headers or {}).items(): self.send_header(k,v)
        try:self.end_headers(); self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError,TimeoutError):pass
    def body(self):
        n=int(self.headers.get("Content-Length","0"))
        if n<0 or n>65536: raise Error("Invalid request length")
        data=json.loads(self.rfile.read(n))
        if not isinstance(data,dict): raise Error("Expected JSON object")
        return data
    def do_GET(self):
        try:
            u=urlsplit(self.path); p=u.path
            if p in ("/","/app.js","/style.css"):
                file={"/":"index.html","/app.js":"app.js","/style.css":"style.css"}[p]
                return self.reply(200,(STATIC/file).read_bytes(),{"index.html":"text/html; charset=utf-8","app.js":"text/javascript","style.css":"text/css"}[file])
            role=token_role(self)
            if not role:return self.reply(401,{"error":"Sign in"})
            if p=="/api/state":
                return self.reply(200,state_snapshot(role))
            if p=="/api/progress":
                return self.reply(200,{"operation":operation(),"pending":(DATA/"transaction.json").exists()})
            if p=="/api/preview":
                mid=parse_qs(u.query).get("id",[""])[0]
                job=operation()
                if job and job["active"]:raise Busy("Preview temporarily unavailable during server restart")
                if not LOCK.acquire(timeout=1):raise Busy("Preview temporarily unavailable")
                try:
                    maps,_=catalog(); m=next((x for x in maps if x["id"]==mid),None)
                    if not m or not m["preview"]:return self.reply(404,{"error":"No preview"})
                    source=archives()[m["archive"]] if m["archive"] else Path(os.environ["STOCK_LEVELS_DIR"])/m["stockzip"]
                    with zipfile.ZipFile(source) as z:b=z.read(m["preview"])
                    mime={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp"}[Path(m["preview"]).suffix.lower()]
                    if not (b.startswith(b"\x89PNG\r\n\x1a\n") or b.startswith(b"\xff\xd8\xff") or (b[:4]==b"RIFF" and b[8:12]==b"WEBP")):raise Error("Invalid preview")
                finally:LOCK.release()
                return self.reply(200,b,mime)
            return self.reply(404,{"error":"Not found"})
        except Busy as e:return self.reply(409,{"error":str(e)})
        except Exception as e: return self.reply(400,{"error":str(e)[:300]})
    def do_POST(self):
        try:
            if self.headers.get("X-Map-Manager")!="1":return self.reply(403,{"error":"Invalid request"})
            p=urlsplit(self.path).path
            if p=="/api/login":
                data=self.body(); user=data.get("user"); pw=data.get("password")
                if not isinstance(pw,str) or len(pw)>1024: raise Error("Invalid credentials")
                with SESSION_LOCK:
                    now=time.time(); ip=self.client_address[0]
                    count,until=ATTEMPTS.get(ip,(0,now+60))
                    if now>until: count,until=0,now+60
                    if count>=8:return self.reply(429,{"error":"Too many attempts; wait a minute"})
                    expected=os.getenv("ADMIN_PASSWORD" if user=="admin" else "FAMILY_PASSWORD","") if user in ("admin","family") else ""
                    if not expected or not hmac.compare_digest(pw.encode(),expected.encode()):
                        ATTEMPTS[ip]=(count+1,until); return self.reply(401,{"error":"Invalid credentials"})
                    ATTEMPTS.pop(ip,None)
                    for t,s in list(SESSIONS.items()):
                        if s[1]<now: SESSIONS.pop(t,None)
                    token=secrets.token_urlsafe(32); SESSIONS[token]=(user,now+43200)
                    cookie="bm_session="+token+"; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200"+("; Secure" if os.getenv("SECURE_COOKIE")=="1" else "")
                    return self.reply(200,{"role":user},headers={"Set-Cookie":cookie})
            role=token_role(self)
            if not role:return self.reply(401,{"error":"Sign in"})
            if p=="/api/logout":
                c=SimpleCookie(self.headers.get("Cookie",""))
                with SESSION_LOCK:SESSIONS.pop(c["bm_session"].value,None)
                return self.reply(200,{"ok":True},headers={"Set-Cookie":"bm_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})
            if role!="admin" and (role!="family" or p not in ("/api/switch","/api/profile")):return self.reply(403,{"error":"Administrator only"})
            if p=="/api/upload":
                # Raw ZIP body streams to temporary file; never unpack archives.
                if (operation() or {}).get("active"):raise Busy("Wait for the current operation")
                name=self.headers.get("X-Filename",""); n=int(self.headers.get("Content-Length","0"))
                if not ZIP_RE.fullmatch(name) or not 0<n<=LIMIT:raise Error("Invalid ZIP name or size")
                if shutil.disk_usage(PARKED).free < n+64*1024*1024:
                    raise Error("Insufficient disk space for upload")
                fd,tmp=tempfile.mkstemp(dir=PARKED,prefix=".upload-")
                try:
                    with os.fdopen(fd,"wb") as f:
                        remaining=n
                        while remaining:
                            b=self.rfile.read(min(remaining,1024*1024))
                            if not b: raise Error("Incomplete upload")
                            f.write(b); remaining-=len(b)
                    found=inspect_zip(Path(tmp))
                    claim()
                    try:
                        if (DATA/"transaction.json").exists(): raise Error("Recovery required")
                        if name.casefold() in {n.casefold() for n in archives()}: raise Error("ZIP already exists; no overwrite")
                        os.rename(tmp,PARKED/name); audit(role+" uploaded "+name)
                    finally:LOCK.release()
                    return self.reply(200,{"ok":True,"maps":len(found)})
                finally:
                    if os.path.exists(tmp):os.unlink(tmp)
            data=self.body()
            claim(); handed_off=False; response={"ok":True}
            try:
                if p=="/api/switch":
                    if data.get("confirm") is not True:raise Error("Restart confirmation required")
                    if (DATA/"transaction.json").exists():raise Error("Recovery required")
                    mid=data.get("map")
                    if not check_map(mid):raise Error("Invalid map")
                    response=start_job_locked(lambda:switch(mid,role),"Preparing map switch");handed_off=True
                elif p=="/api/profile":
                    if (DATA/"transaction.json").exists():raise Error("Recovery required")
                    maps,mods=catalog(); mid=data.get("map"); selected=data.get("mods")
                    if not isinstance(mid,str) or mid not in {m["id"] for m in maps if not m.get("conflict")}:raise Error("Unknown or conflicting map")
                    if not isinstance(selected,list) or any(not isinstance(s,str) for s in selected) or not set(selected)<={x["name"] for x in mods if not x["error"]}:raise Error("Invalid profile")
                    apply=data.get("apply") is True
                    if apply and (data.get("confirm") is not True or data.get("reset")):
                        raise Error("Restart confirmation required")
                    pr=profiles()
                    if data.get("reset"):pr.pop(mid,None)
                    else:pr[mid]=sorted(set(selected))
                    atomic(DATA/"profiles.json",pr); audit(role+" saved profile "+mid)
                    if apply:
                        def apply_profile():
                            try:switch(mid,role)
                            except Exception as e:raise Error("Profile saved; apply failed: "+str(e)) from None
                        response=start_job_locked(apply_profile,"Preparing profile and restart");handed_off=True
                elif p=="/api/recover":
                    j=load(DATA/"transaction.json",None)
                    if not j:raise Error("No pending transaction")
                    def recover():
                        a=amp()
                        if tuple(j["nodes"])!=tuple(a.settings()):raise Error("Server configuration nodes changed; manual recovery needed")
                        restore(a,j); audit(role+" recovered transaction")
                    response=start_job_locked(recover,"Preparing recovery");handed_off=True
                else:return self.reply(404,{"error":"Not found"})
            finally:
                if not handed_off:LOCK.release()
            return self.reply(202 if handed_off else 200,response)
        except Busy as e:return self.reply(409,{"error":str(e)})
        except Exception as e:
            log.warning("Request failed: %s",type(e).__name__)
            return self.reply(400,{"error":str(e)[:400]})
if __name__=="__main__":
    logging.basicConfig(level=logging.INFO); init()
    ThreadingHTTPServer(("0.0.0.0",int(os.getenv("PORT","8080"))),Handler).serve_forever()
