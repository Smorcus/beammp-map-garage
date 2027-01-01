#!/usr/bin/env bash
# Real Docker API integration with a synthetic ich777-style wrapper. No game
# image, game assets, real server or external update endpoints are involved.
set -euo pipefail
image="${1:-beammp-map-garage:ci}"
fixture="ghcr.io/ich777/beamng-mp-server:garage-fixture-$$"
dir=$(mktemp -d)
target="garage-stuck-beammp-$$"
controller="garage-stuck-controller-$$"
dashboard="garage-stuck-dashboard-$$"
cleanup() {
    rc=$?
    if [ "$rc" != 0 ]; then
        docker logs "$controller" 2>&1 || true
        docker logs "$dashboard" 2>&1 || true
        docker logs "$target" 2>&1 || true
    fi
    docker rm -f "$dashboard" "$controller" "$target" >/dev/null 2>&1 || true
    docker image rm "$fixture" >/dev/null 2>&1 || true
    rm -rf "$dir"
    exit "$rc"
}
trap cleanup EXIT
mkdir -p "$dir/server/Resources/Client" "$dir/control" "$dir/data" "$dir/fixture"
printf '[General]\nAuthKey = "fixture-only"\nMap = "/levels/italy/info.json"\nResourceFolder = "Resources"\n' > "$dir/server/ServerConfig.toml"
cat > "$dir/fixture/start.sh" <<'PY'
#!/usr/local/bin/python
# Mimic the reviewed wrapper with a stuck child identifiable by docker top.
import signal, subprocess, sys, time
from datetime import datetime
def emit(line):
    with open("/beamngmp/Server.log","a",encoding="utf-8") as f:f.write(line+"\n")
    print(line,flush=True)
def message(line):
    emit(datetime.now().strftime("[%d/%m/%y %H:%M:%S] [INFO] ")+line)
def stop(*args):
    emit("> exit")
    message("gracefully shutting down")
    for i in range(1,10):message(f"Subsystem {i}/9 shutting down")
    message("Shutdown.")
    # Deliberately never exit, just like the real failed shutdown.
signal.signal(signal.SIGTERM,stop)
subprocess.Popen([sys.executable,"-c","import ctypes,time; ctypes.CDLL(None).prctl(15,b'BeamMP-Server',0,0,0); time.sleep(3600)"])
message("BeamMP Server v3.9.3")
message("ALL SYSTEMS STARTED SUCCESSFULLY, EVERYTHING IS OKAY")
while True:time.sleep(1)
PY
cat > "$dir/fixture/Dockerfile" <<EOF
FROM $image
USER 0:0
WORKDIR /
COPY --chmod=755 start.sh /opt/scripts/start.sh
ENV DATA_DIR=/beamngmp GAME_PARAMS="" ENABLE_WEBMANAGER=true
ENTRYPOINT ["/opt/scripts/start.sh"]
EOF
docker build -q -t "$fixture" "$dir/fixture"
uid=$(id -u); gid=$(id -g)
docker run -d --name "$target" --no-healthcheck --user "$uid:$gid" --restart unless-stopped \
  -v "$dir/server:/beamngmp" "$fixture" >/dev/null
docker run -d --name "$controller" --no-healthcheck --user 0:0 --network none --read-only --tmpfs /tmp \
  -v /var/run/docker.sock:/var/run/docker.sock -v "$dir/server:/server" -v "$dir/control:/control" \
  -e CONTROLLER_MODE=docker -e TARGET_PROFILE=ich777 -e TARGET_CONTAINER="$target" -e TARGET_HOST_DIR="$dir/server" \
  -e TARGET_CONTAINER_DIR=/beamngmp -e SERVER_DIR=/server -e CONTROL_SOCKET=/control/garage.sock -e CONTROL_GID="$gid" \
  -e STANDALONE_SHUTDOWN_WORKAROUND=1 -e STANDALONE_WAIT_SECONDS=150 \
  "$image" python standalone.py >/dev/null
docker run -d --name "$dashboard" --user "$uid:$gid" --read-only --tmpfs /tmp --cap-drop ALL \
  -e DEMO_MODE=0 -e SERVER_BACKEND=standalone -e CONTROL_SOCKET=/control/garage.sock -e ADMIN_PASSWORD=test-standalone-admin -e FAMILY_PASSWORD=test-standalone-family \
  -e STANDALONE_WAIT_SECONDS=150 -v "$dir/server/Resources:/resources" -v "$dir/control:/control:ro" -v "$dir/data:/data" \
  -p 127.0.0.1::8080 "$image" >/dev/null
port=$(docker port "$dashboard" 8080/tcp | cut -d: -f2)
python3 - "$port" <<'PY'
import sys,time,json,urllib.request,http.cookiejar,urllib.error
base="http://127.0.0.1:"+sys.argv[1]
client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def api(path,data=None,opener=client):
    req=urllib.request.Request(base+"/api/"+path,data=None if data is None else json.dumps(data).encode(),headers={"Content-Type":"application/json","X-Map-Manager":"1"})
    with opener.open(req,timeout=4) as r:return json.load(r)
for _ in range(30):
    try:
        api("login",{"user":"family","password":"test-standalone-family"})
        state=api("state")
        if state["status"].get("verified") and state["status"].get("state")==20:break
    except OSError:pass
    time.sleep(1)
else:raise SystemExit("Fixture not ready")
start=time.monotonic()
job_id=api("switch",{"map":"/levels/utah/info.json","confirm":True})["operation"]["id"]
seen_grace=False
# Confirm a second browser can log in and see progress throughout shutdown.
second=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
assert api("login",{"user":"admin","password":"test-standalone-admin"},second)["role"]=="admin"
for _ in range(150):
    job=api("progress",opener=second)["operation"]
    assert job["id"]==job_id
    if "60 seconds" in job["phase"]:
        seen_grace=True
        assert api("state",opener=second)["busy"]
        try:
            api("switch",{"map":"/levels/gridmap_v2/info.json","confirm":True},second)
        except urllib.error.HTTPError as e:assert e.code==409
        else:raise AssertionError("Parallel switch accepted")
    if not job["active"]:
        assert job["ok"],job
        break
    time.sleep(1)
else:raise SystemExit("Fallback transaction did not finish")
assert seen_grace,"Shutdown grace phase not observed"
assert time.monotonic()-start>=60,"Grace period too short"
state=api("state")
assert state["status"]["current"]=="/levels/utah/info.json"
assert state["status"]["state"]==20
assert not state["pending"]
PY
grep -F 'Map = "/levels/utah/info.json"' "$dir/server/ServerConfig.toml"
test "$(docker inspect "$target" --format '{{.State.Running}}')" = true
test ! -e "$dir/data/transaction.json"
docker logs "$controller" 2>&1 | grep -F 'terminating pinned ich777 container'
echo "Real Docker guarded shutdown/restart smoke test passed (synthetic BeamMP process)"
