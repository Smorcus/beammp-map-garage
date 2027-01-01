"""Restricted local controller for standalone BeamMP. No TCP listener.
Run as a separate trusted component; Docker socket access is host-level authority.
"""
import http.client
import json
import logging
import calendar
from datetime import datetime
import os
import re
import socket
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
import tomllib
from pathlib import Path, PurePosixPath

log = logging.getLogger("standalone-controller")

class ControlError(Exception): pass

MAP = re.compile(r"/levels/([A-Za-z0-9_. -]+)/info\.json\Z")

def valid_map(value):
    m = MAP.fullmatch(value) if isinstance(value, str) and len(value)<=100 else None
    return bool(m and m[1] not in ('.', '..'))

# Docker timestamps are UTC RFC3339Nano; preserve nanosecond precision so
# entries replayed within the same second as Stop cannot count as fresh.
def docker_log_stamp(line):
    m=re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z (.*)",line)
    if not m:return None
    try:stamp=calendar.timegm(datetime.strptime(m[1],"%Y-%m-%dT%H:%M:%S").timetuple())*10**9+int((m[2] or "").ljust(9,"0"))
    except ValueError:return None
    return stamp,m[3]

def log_text(body,tty):
    if tty:return body.decode("utf-8","replace")
    # Docker non-TTY stream: 8-byte header, big-endian payload length.
    chunks=[]; i=0
    while i<len(body):
        if len(body)-i<8 or body[i] not in (1,2) or body[i+1:i+4]!=b"\0\0\0":
            raise ControlError("Invalid Docker log frame")
        n=int.from_bytes(body[i+4:i+8],"big")
        if i+8+n>len(body):raise ControlError("Truncated Docker log frame")
        if body[i]==1:chunks.append(body[i+8:i+8+n])
        i+=8+n
    return b"".join(chunks).decode("utf-8","replace")

def shutdown_sequence(entries,require_exit):
    step=-1;completed=None
    for stamp,contents in entries:
        if contents=="> exit":
            step=0;completed=None;continue
        info=re.fullmatch(r"\[\d{2}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}\] \[INFO\] (.*)",contents)
        if not info:continue
        msg=info[1]
        if msg.startswith("BeamMP Server v") or msg.startswith("ALL SYSTEMS STARTED"):
            step=-1;completed=None;continue
        if msg=="gracefully shutting down":
            step=1 if step==0 or not require_exit else -1;completed=None
        elif re.fullmatch(r"Subsystem \d+/\d+ shutting down",msg):
            step=step+1 if 1<=step<=9 and msg==f"Subsystem {step}/9 shutting down" else -1
        elif msg=="Shutdown.":
            completed=(stamp,contents) if step==10 else None;step=-1
    return completed

def shutdown_marker(text,started,now):
    # Exact observed ich777 stdout sequence, fresh exit and every subsystem.
    entries=[];last=started
    for line in text.splitlines():
        parsed=docker_log_stamp(line.rstrip("\r"))
        if not parsed:continue
        stamp,contents=parsed
        if stamp<=started:continue
        if stamp>now or stamp<last:return None
        last=stamp;entries.append((stamp,contents))
    return shutdown_sequence(entries,require_exit=True)

class LogCursor:
    """Corroborate Docker output against bytes appended to the real Server.log.
    The wrapper tails old logs at startup, so Docker timestamps alone are not
    enough. Rotation, truncation, changed anchor or oversized data disable it.
    """
    def __init__(self,path):
        self.path=Path(path)
        # Keep the original inode alive until this stop attempt is finished.
        # Closing and reopening would allow an unlinked inode to be reused.
        self.fd=self.open()
        try:
            s=os.fstat(self.fd);self.identity=(s.st_dev,s.st_ino);self.offset=s.st_size
            self.anchor=os.pread(self.fd,min(256,self.offset),max(0,self.offset-256))
            if len(self.anchor)!=min(256,self.offset):raise ControlError("Server log changed")
        except Exception:
            self.close();raise
    def close(self):
        if self.fd is not None:
            os.close(self.fd);self.fd=None
    def __enter__(self):return self
    def __exit__(self,*args):self.close()
    def open(self):
        fd=os.open(self.path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd);raise ControlError("Server log is not a regular file")
        return fd
    def marker(self):
        if self.fd is None:raise ControlError("Server log baseline closed")
        fd=self.open()
        try:
            s=os.fstat(fd)
            if (s.st_dev,s.st_ino)!=self.identity or not 0<=s.st_size-self.offset<=2*1024*1024:raise ControlError("Server log rotated, shrank or grew too large")
            if os.pread(fd,len(self.anchor),self.offset-len(self.anchor))!=self.anchor:raise ControlError("Server log was rewritten")
            body=os.pread(fd,s.st_size-self.offset,self.offset)
        finally:os.close(fd)
        # Exclude an incomplete pre-stop line and trailing unflushed line.
        if self.anchor and not self.anchor.endswith(b"\n"):body=body.partition(b"\n")[2]
        body=body[:body.rfind(b"\n")+1]
        return shutdown_sequence(enumerate(body.decode("utf-8","replace").splitlines()),require_exit=False)

class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=15):
        super().__init__('localhost', timeout=timeout)
        self.path = path
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)

class DockerControl:
    def __init__(self, name, root, target_dir, resources='Resources', sock='/var/run/docker.sock', profile='direct', shutdown_fallback=False, stop_wait=660, log_path=None):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',name):
            raise ControlError('Invalid target container name')
        self.sock, self.root, self.target_dir, self.resources = sock, str(root), str(PurePosixPath(target_dir)), resources
        if profile not in ('direct','ich777'):raise ControlError('Unknown Docker target profile')
        self.profile=profile
        if shutdown_fallback and profile!='ich777':raise ControlError('Shutdown fallback is only supported for the ich777 profile')
        if not 1<=stop_wait<=3600:raise ControlError('Invalid standalone wait interval')
        self.shutdown_fallback=shutdown_fallback;self.stop_wait=stop_wait;self.log_path=log_path
        self.log_cursor=None
        self.stop_detail=None
        self.api=""
        version=self.request("GET","/version")
        versions=(version.get("ApiVersion",""),version.get("MinAPIVersion","1.42"))
        if any(not re.fullmatch(r"1\.[0-9]+",v) for v in versions):raise ControlError("Unrecognized Docker API version")
        maximum,minimum=(int(v.split(".")[1]) for v in versions)
        if maximum<42 or minimum>maximum:raise ControlError("Docker API 1.42 or later required")
        self.api="/v1."+str(max(42,minimum))
        if not self.root.startswith('/') or not self.target_dir.startswith('/'):
            raise ControlError('Absolute server paths required')
        info=self.request('GET','/containers/'+name+'/json')
        self.id=info.get('Id','')
        if not re.fullmatch(r'[0-9a-f]{64}',self.id): raise ControlError('Invalid Docker container identity')
        self.identity='docker:'+self.id
        self.worker=None; self.stop_error=False
        self.inspect()
    def request(self,method,path,timeout=15,raw=False):
        c=UnixHTTP(self.sock,timeout)
        try:
            c.request(method,self.api+path)
            r=c.getresponse(); body=r.read(8*1024*1024+1)
            if len(body)>8*1024*1024:raise ControlError("Docker response too large")
            if r.status not in (200,204,304): raise ControlError('Docker request failed (HTTP '+str(r.status)+')')
            return body if raw else json.loads(body) if body else None
        finally:c.close()
    def inspect(self):
        d=self.request('GET','/containers/'+self.id+'/json')
        if d.get('Id')!=self.id: raise ControlError('Docker target identity changed')
        config=d['Config']; mounts=d.get('Mounts',[])
        self.tty=config.get('Tty') is True
        if not any(m.get('Type')=='bind' and m.get('Source')==self.root and m.get('Destination')==self.target_dir and m.get('RW') for m in mounts):
            raise ControlError('Target container does not have the expected writable server directory bind')
        for m in mounts:
            dest=PurePosixPath(m.get('Destination','/'))
            if dest in (PurePosixPath(self.target_dir)/'ServerConfig.toml',PurePosixPath(self.target_dir)/self.resources) or PurePosixPath(self.target_dir) in dest.parents:
                raise ControlError('Nested server mounts are not supported')
        if self.profile=='direct':
            if config.get('WorkingDir')!=self.target_dir: raise ControlError('Target working directory must be the server directory')
        else:
            # Explicit opt-in for the reviewed ich777 wrapper, which cds to DATA_DIR
            # and handles SIGTERM by sending exit through its tmux console.
            image=config.get('Image','')
            if not re.fullmatch(r'(?:ghcr\.io/|docker\.io/)?ich777/beamng-mp-server(?::[A-Za-z0-9_.-]+|@sha256:[0-9a-f]{64})?',image):
                raise ControlError('ich777 profile requires the ich777 BeamNG-MP image')
            if config.get('Entrypoint')!=['/opt/scripts/start.sh'] or config.get('Cmd') not in (None,[]):
                raise ControlError('Unexpected ich777 startup command')
            env=dict(item.split('=',1) for item in config.get('Env',[]) if '=' in item)
            if self.target_dir!='/beamngmp' or env.get('DATA_DIR')!=self.target_dir or env.get('GAME_PARAMS','').strip() or env.get('ENABLE_WEBMANAGER')!='true':
                raise ControlError('ich777 requires DATA_DIR=/beamngmp, empty GAME_PARAMS and ENABLE_WEBMANAGER=true')
            if config.get('WorkingDir') not in ('','/',self.target_dir,None):
                raise ControlError('Unexpected ich777 working directory')
            if any(m.get('Destination')!=self.target_dir for m in mounts):
                raise ControlError('ich777 profile does not support extra mounts or custom startup scripts')
        if any(item.split('=',1)[0].upper() in ('BEAMMP_MAP','BEAMMP_RESOURCEFOLDER','BEAMMP_RESOURCE_FOLDER') for item in config.get('Env',[])):
            raise ControlError('Remove BeamMP map/resource environment overrides first')
        return d['State']
    def status(self):
        s=self.inspect(); state=s.get('Status')
        if self.worker and self.worker.is_alive(): return 40
        if state in ('created','exited') and not s.get('Running') and not s.get('Restarting') and s.get('Pid',0)==0:return 0
        if self.stop_error: raise ControlError('Docker stop failed; inspect target manually')
        if state=='running' and s.get('Running') and not s.get('Paused') and not s.get('Restarting'):
            health=s.get('Health',{}).get('Status')
            if health=='unhealthy':return 100
            if health=='starting':return 10
            if self.profile=='ich777':
                # Container PID 1 may be running an update or sleeping on failure.
                # Require the actual BeamMP process, not just a healthy wrapper.
                if self.beam_pid() is None:return 10
            return 20
        return 100 if state=='dead' else 40
    def beam_pid(self):
        top=self.request('GET','/containers/'+self.id+'/top?ps_args=-eo%20pid%2Ccomm')
        titles=top.get('Titles',[])
        column=next((i for i,t in enumerate(titles) if t in ('COMMAND','CMD','COMM')),None)
        if column is None or 'PID' not in titles:raise ControlError('Unexpected Docker process listing')
        pid=titles.index('PID')
        pids=[row[pid] for row in top.get('Processes',[]) if len(row)>max(column,pid) and row[column]=='BeamMP-Server']
        return str(pids[0]) if len(pids)==1 and str(pids[0]).isdigit() else None
    def signature(self):
        # No fallback against a recreated/restarted target, an updater, or a
        # different BeamMP PID. Revalidate the profile and mount too.
        s=self.inspect()
        if s.get('Status')!='running' or not s.get('Running') or s.get('Paused') or s.get('Restarting'):return None
        if not s.get('StartedAt') or not s.get('Pid'):return None
        pid=self.beam_pid()
        return (s['StartedAt'],s['Pid'],pid) if pid else None
    def fresh_marker(self,started):
        path=f'/containers/{self.id}/logs?stdout=1&stderr=0&timestamps=1&since={started//10**9}&tail=512'
        body=self.request('GET',path,raw=True)
        marker=shutdown_marker(log_text(body,self.tty),started,time.time_ns())
        appended=self.log_cursor.marker()
        return marker if marker and appended and marker[1]==appended[1] else None
    def monitor_shutdown(self,request,signature,started,deadline):
        observed=None
        try:
            while request.is_alive() and time.monotonic()<deadline:
                if self.signature()!=signature:
                    self.stop_detail='Graceful stop pending; process identity changed, fallback disabled'
                    return
                marker=self.fresh_marker(started)
                if marker is not None:
                    if observed is None or observed[0]!=marker:
                        observed=(marker,time.monotonic())
                        self.stop_detail='BeamMP reported shutdown; allowing 60 seconds for cleanup'
                        log.info("Fresh BeamMP shutdown sequence detected; allowing 60 seconds for cleanup")
                    if time.monotonic()-observed[1]>=60:
                        # Recheck just before kill. Only one attempt within the
                        # original stop window, never on timeout alone.
                        if (time.monotonic()<deadline and request.is_alive()
                            and self.signature()==signature and self.fresh_marker(started)==marker
                            and request.is_alive() and time.monotonic()<deadline):
                            self.stop_detail='Terminating stuck container after verified shutdown sequence'
                            log.warning("BeamMP still running after shutdown grace period; terminating pinned ich777 container")
                            self.request('POST','/containers/'+self.id+'/kill?signal=SIGKILL')
                        return
                else:
                    observed=None
                time.sleep(2)
        except Exception:
            self.stop_detail='Graceful stop pending; shutdown evidence unavailable, fallback disabled'
            log.warning("Shutdown fallback unavailable; waiting for natural stop")
    def stop(self):
        if self.status()!=20: raise ControlError('Target is not running normally')
        self.stop_error=False;self.stop_detail='Graceful shutdown requested'
        signature=None;self.log_cursor=None
        if self.shutdown_fallback:
            try:
                self.log_cursor=LogCursor(self.log_path)
                signature=self.signature()
            except Exception:
                self.stop_detail="Graceful stop pending; cannot establish fresh log/process baseline"
                log.warning("Cannot establish shutdown log/process baseline; fallback disabled")
            if not signature and self.log_cursor:
                self.log_cursor.close();self.log_cursor=None
        def stop_request():
            try:self.request('POST','/containers/'+self.id+'/stop?t=-1'+('&signal=SIGTERM' if self.profile=='ich777' else ''),timeout=None)
            except Exception:self.stop_error=True
        def supervise():
            started=time.time_ns();deadline=time.monotonic()+self.stop_wait
            request=threading.Thread(target=stop_request,daemon=True)
            try:
                request.start()
                if signature:self.monitor_shutdown(request,signature,started,deadline)
            finally:self.log_cursor.close()
            request.join()
        self.worker=threading.Thread(target=supervise if signature else stop_request,daemon=True)
        try:self.worker.start()
        except Exception:
            if self.log_cursor:self.log_cursor.close()
            raise
    def start(self):
        if self.status()!=0:raise ControlError('Target not stopped')
        self.stop_error=False;self.stop_detail=None
        self.request('POST','/containers/'+self.id+'/start')

class SystemdControl:
    def __init__(self,unit,root):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\.service',unit):raise ControlError('Invalid service unit')
        self.unit,self.root=unit,str(root)
        self.identity='systemd:'+unit+':'+self.root
        self.inspect()
    def run(self,*args):
        p=subprocess.run(['systemctl',*args,self.unit],capture_output=True,text=True,timeout=15,check=False)
        if p.returncode:raise ControlError('systemctl operation failed; check fixed service unit')
        return p.stdout
    def inspect(self):
        props='Id,LoadState,ActiveState,SubState,MainPID,ControlPID,WorkingDirectory,SendSIGKILL,KillMode,Type,Environment,EnvironmentFiles,ExecStop,TimeoutStopUSec,ControlGroup'
        d=dict(x.split('=',1) for x in self.run('show','--property='+props).splitlines() if '=' in x)
        if d.get('Id')!=self.unit or d.get('LoadState')!='loaded' or d.get('WorkingDirectory')!=self.root:raise ControlError('Service unit or working directory mismatch')
        if d.get('SendSIGKILL')!='no' or d.get('KillMode')!='control-group' or d.get('TimeoutStopUSec')!='infinity' or d.get('ExecStop') or d.get('Type') not in ('simple','exec','notify'):
            raise ControlError('Use a direct service with SendSIGKILL=no, KillMode=control-group, TimeoutStopSec=infinity and no ExecStop')
        if d.get('EnvironmentFiles') or re.search(r'BEAMMP_(MAP|RESOURCE_?FOLDER)=',d.get('Environment',''),re.I):raise ControlError('Remove service environment files/map overrides')
        return d
    def status(self):
        d=self.inspect(); s=d.get('ActiveState')
        if s=='inactive' and d.get('MainPID')=='0' and d.get('ControlPID')=='0':
            group=d.get('ControlGroup','')
            if group:
                path=Path('/sys/fs/cgroup')/group.lstrip('/')/'cgroup.events'
                if path.exists() and 'populated 0' not in path.read_text().splitlines():return 40
            return 0
        if s=='active' and d.get('SubState')=='running' and int(d.get('MainPID','0'))>0:return 20
        return 100 if s=='failed' else 40
    def stop(self):
        if self.status()!=20:raise ControlError('Service not running normally')
        self.run('stop','--no-block')
    def start(self):
        if self.status()!=0:raise ControlError('Service not stopped')
        self.run('start','--no-block')

class Controller:
    def __init__(self,backend,root,resources='Resources'):
        self.backend,self.root=backend,Path(root)
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_. -]{0,80}',resources) or resources in ('.','..'):raise ControlError('Invalid resource directory name')
        self.resources=resources; self.config=self.root/'ServerConfig.toml'
        self.read()
    def read(self):
        if self.root.is_symlink() or self.config.is_symlink() or not self.config.is_file():raise ControlError('ServerConfig.toml must be a regular file')
        if self.config.stat().st_size>1024*1024:raise ControlError('Server configuration is too large')
        try:
            raw=self.config.read_bytes(); data=tomllib.loads(raw.decode('utf-8')); general=data['General']; value=general['Map']
        except (OSError,UnicodeError,ValueError,KeyError,TypeError):raise ControlError('Cannot read BeamMP General.Map') from None
        if not valid_map(value):raise ControlError('Invalid current General.Map')
        if general.get('ResourceFolder','Resources')!=self.resources:raise ControlError('Configured ResourceFolder does not match controller')
        p=self.root/self.resources
        if p.is_symlink() or not (p/'Client').is_dir():raise ControlError('Missing server Resources/Client')
        return raw,data,value,p
    def set_map(self,value):
        if not valid_map(value):raise ControlError('Invalid map path')
        if self.backend.status()!=0:raise ControlError('Refusing config writes before confirmed stop')
        raw,data,old,_=self.read()
        if old==value:return
        # Restrict edits to a conventional one-line Map assignment in [General].
        lines=raw.decode('utf-8').splitlines(keepends=True); section=None; found=[]
        for i,line in enumerate(lines):
            header=re.match(r'^\s*\[([^\[\]]+)\]\s*(?:#.*)?$',line.rstrip('\r\n'))
            if header:section=header[1].strip()
            if section=='General':
                m=re.fullmatch(r'([ \t]*Map[ \t]*=[ \t]*)("[^"\r\n]*"|\'[^\'\r\n]*\')([ \t]*(?:#[^\r\n]*)?)(\r?\n)?',line)
                if m:found.append((i,m))
        if len(found)!=1:raise ControlError('Expected one simple General.Map assignment')
        i,m=found[0];lines[i]=m[1]+json.dumps(value)+m[3]+(m[4] or '')
        replacement=''.join(lines).encode();data['General']['Map']=value
        try:parsed=tomllib.loads(replacement.decode())
        except ValueError:raise ControlError('Map configuration edit failed validation') from None
        if parsed!=data:raise ControlError('Map edit would modify unrelated configuration')
        st=self.config.stat();fd,tmp=tempfile.mkstemp(dir=self.root,prefix='.map-garage-')
        try:
            with os.fdopen(fd,'wb') as f:
                f.write(replacement);f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),stat.S_IMODE(st.st_mode));os.fchown(f.fileno(),st.st_uid,st.st_gid);os.fsync(f.fileno())
            if self.backend.status()!=0 or self.config.read_bytes()!=raw:raise ControlError('Server or configuration changed during edit')
            os.replace(tmp,self.config)
            fd=os.open(self.root,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        if self.read()[2]!=value:raise ControlError('Map readback mismatch')
    def handle(self,req):
        if not isinstance(req,dict):raise ControlError('Invalid request')
        op=req.get('op')
        if set(req)!=({'op','map'} if op=='set_map' else {'op'}):raise ControlError('Invalid request fields')
        if op=='inspect':
            _,_,value,p=self.read();s=p.stat()
            return {'state':self.backend.status(),'map':value,'identity':self.backend.identity,'resource_inode':[s.st_dev,s.st_ino],'detail':getattr(self.backend,'stop_detail',None)}
        if op=='set_map':self.set_map(req['map'])
        elif op=='stop':self.backend.stop()
        elif op=='start':self.backend.start()
        else:raise ControlError('Unknown operation')
        return {'ok':True}

class LocalHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            line=self.rfile.readline(4097)
            if len(line)>4096 or not line.endswith(b'\n'):raise ControlError('Invalid request length')
            with self.server.lock:result=self.server.controller.handle(json.loads(line))
        except ControlError as e:result={'error':str(e)}
        except Exception:result={'error':'Controller operation failed; inspect local controller logs'}
        try:self.wfile.write(json.dumps(result).encode()+b'\n')
        except OSError:pass

class LocalServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads=True
    def __init__(self,path,controller):
        self.controller=controller;self.lock=threading.Lock()
        super().__init__(str(path),LocalHandler)

def rpc(path,req):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(30);s.connect(str(path));s.sendall(json.dumps(req).encode()+b'\n')
        with s.makefile('rb') as f:line=f.readline(4097)
    if len(line)>4096 or not line.endswith(b'\n'):raise ControlError('Invalid controller response')
    data=json.loads(line)
    if not isinstance(data,dict):raise ControlError('Invalid controller response')
    if 'error' in data:raise ControlError(data['error'])
    return data

def main():
    logging.basicConfig(level=logging.INFO)
    root=Path(os.environ['SERVER_DIR']); mode=os.environ['CONTROLLER_MODE']; resources=os.getenv('SERVER_RESOURCES_SUBDIR','Resources')
    if mode=='docker':backend=DockerControl(os.environ['TARGET_CONTAINER'],os.environ['TARGET_HOST_DIR'],os.environ['TARGET_CONTAINER_DIR'],resources,profile=os.getenv('TARGET_PROFILE','direct'),shutdown_fallback=os.getenv('STANDALONE_SHUTDOWN_WORKAROUND','0')=='1',stop_wait=int(os.getenv('STANDALONE_WAIT_SECONDS','660')),log_path=root/'Server.log')
    elif mode=='systemd':backend=SystemdControl(os.environ['TARGET_SERVICE'],root)
    else:raise ControlError('Invalid controller mode')
    controller=Controller(backend,root,resources)
    path=Path(os.environ['CONTROL_SOCKET']);path.parent.mkdir(mode=0o750,parents=True,exist_ok=True)
    if os.path.lexists(path):
        if not stat.S_ISSOCK(path.lstat().st_mode):raise ControlError('Control socket path already exists and is not a socket')
        try:
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as probe:probe.settimeout(1);probe.connect(str(path))
        except ConnectionRefusedError:path.unlink()
        else:raise ControlError('Controller is already running')
    os.umask(0o117)
    with LocalServer(path,controller) as server:
        os.chown(path,-1,int(os.getenv('CONTROL_GID','1000')));os.chmod(path,0o660)
        print('Standalone controller ready',flush=True)
        try:server.serve_forever()
        finally:path.unlink(missing_ok=True)

if __name__=='__main__':main()
