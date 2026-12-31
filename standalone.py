"""Restricted local controller for standalone BeamMP. No TCP listener.
Run as a separate trusted component; Docker socket access is host-level authority.
"""
import http.client
import json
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

class ControlError(Exception): pass

MAP = re.compile(r"/levels/([A-Za-z0-9_. -]+)/info\.json\Z")

def valid_map(value):
    m = MAP.fullmatch(value) if isinstance(value, str) and len(value)<=100 else None
    return bool(m and m[1] not in ('.', '..'))

class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=15):
        super().__init__('localhost', timeout=timeout)
        self.path = path
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)

class DockerControl:
    def __init__(self, name, root, target_dir, resources='Resources', sock='/var/run/docker.sock', profile='direct'):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',name):
            raise ControlError('Invalid target container name')
        self.sock, self.root, self.target_dir, self.resources = sock, str(root), str(PurePosixPath(target_dir)), resources
        if profile not in ('direct','ich777'):raise ControlError('Unknown Docker target profile')
        self.profile=profile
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
    def request(self,method,path,timeout=15):
        c=UnixHTTP(self.sock,timeout)
        try:
            c.request(method,self.api+path)
            r=c.getresponse(); body=r.read(8*1024*1024)
            if r.status not in (200,204,304): raise ControlError('Docker request failed (HTTP '+str(r.status)+')')
            return json.loads(body) if body else None
        finally:c.close()
    def inspect(self):
        d=self.request('GET','/containers/'+self.id+'/json')
        if d.get('Id')!=self.id: raise ControlError('Docker target identity changed')
        config=d['Config']; mounts=d.get('Mounts',[])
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
                top=self.request('GET','/containers/'+self.id+'/top?ps_args=-eo%20pid%2Ccomm')
                titles=top.get('Titles',[])
                column=next((i for i,t in enumerate(titles) if t in ('COMMAND','CMD','COMM')),None)
                if column is None:raise ControlError('Unexpected Docker process listing')
                count=sum(1 for row in top.get('Processes',[]) if len(row)>column and row[column]=='BeamMP-Server')
                if count!=1:return 10
            return 20
        return 100 if state=='dead' else 40
    def stop(self):
        if self.status()!=20: raise ControlError('Target is not running normally')
        self.stop_error=False
        def stop():
            try:self.request('POST','/containers/'+self.id+'/stop?t=-1'+('&signal=SIGTERM' if self.profile=='ich777' else ''),timeout=None)
            except Exception:self.stop_error=True
        self.worker=threading.Thread(target=stop,daemon=True);self.worker.start()
    def start(self):
        if self.status()!=0:raise ControlError('Target not stopped')
        self.stop_error=False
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
            return {'state':self.backend.status(),'map':value,'identity':self.backend.identity,'resource_inode':[s.st_dev,s.st_ino]}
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
    root=Path(os.environ['SERVER_DIR']); mode=os.environ['CONTROLLER_MODE']; resources=os.getenv('SERVER_RESOURCES_SUBDIR','Resources')
    if mode=='docker':backend=DockerControl(os.environ['TARGET_CONTAINER'],os.environ['TARGET_HOST_DIR'],os.environ['TARGET_CONTAINER_DIR'],resources,profile=os.getenv('TARGET_PROFILE','direct'))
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
