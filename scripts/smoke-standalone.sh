#!/usr/bin/env bash
set -euo pipefail
image="${1:-beammp-map-garage:ci}"
dir=$(mktemp -d)
target="garage-fake-beammp-$$"
controller="garage-controller-$$"
dashboard="garage-dashboard-$$"
trap 'docker rm -f "$dashboard" "$controller" "$target" >/dev/null 2>&1 || true; rm -rf "$dir"' EXIT
mkdir -p "$dir/server/Resources/Client" "$dir/control" "$dir/data"
printf '[General]\nAuthKey = "test-only"\nMap = "/levels/italy/info.json"\nResourceFolder = "Resources"\n' > "$dir/server/ServerConfig.toml"
# Controller uses root to preserve file ownership; its runtime directory is owned
# by the runner here, but production uses root-owned storage.
uid=$(id -u); gid=$(id -g)
docker run -d --name "$target" --no-healthcheck --user "$uid:$gid" --workdir /game --stop-signal SIGTERM \
  -v "$dir/server:/game" "$image" python -u -c 'import signal,time,sys; signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); print("simulated ready",flush=True); time.sleep(3600)' >/dev/null
docker run -d --name "$controller" --no-healthcheck --user 0:0 --network none --read-only --tmpfs /tmp \
  -v /var/run/docker.sock:/var/run/docker.sock -v "$dir/server:/server" -v "$dir/control:/control" \
  -e CONTROLLER_MODE=docker -e TARGET_CONTAINER="$target" -e TARGET_HOST_DIR="$dir/server" \
  -e TARGET_CONTAINER_DIR=/game -e SERVER_DIR=/server -e CONTROL_SOCKET=/control/garage.sock -e CONTROL_GID="$gid" \
  "$image" python standalone.py >/dev/null
docker run -d --name "$dashboard" --user "$uid:$gid" --read-only --tmpfs /tmp --cap-drop ALL \
  -e DEMO_MODE=0 -e SERVER_BACKEND=standalone -e CONTROL_SOCKET=/control/garage.sock -e ADMIN_PASSWORD=test-standalone-admin -e FAMILY_PASSWORD=test-standalone-family \
  -v "$dir/server/Resources:/resources" -v "$dir/control:/control:ro" -v "$dir/data:/data" -p 127.0.0.1::8080 "$image" >/dev/null
port=$(docker port "$dashboard" 8080/tcp | cut -d: -f2)
python3 - "$port" <<'PY'
import sys,time,json,urllib.request,http.cookiejar
base="http://127.0.0.1:"+sys.argv[1]
client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def api(path,data=None):
    req=urllib.request.Request(base+"/api/"+path,data=None if data is None else json.dumps(data).encode(),headers={"Content-Type":"application/json","X-Map-Manager":"1"})
    with client.open(req,timeout=45) as r:return json.load(r)
for _ in range(30):
    try:
        assert api("login",{"user":"family","password":"test-standalone-family"})["role"]=="family"
        state=api("state")
        if state["status"]["verified"]:break
    except OSError:pass
    time.sleep(1)
else:raise SystemExit("Controller not verified")
assert state["backend"]=="standalone"
assert state["status"]["current"]=="/levels/italy/info.json"
job_id=api("switch",{"map":"/levels/utah/info.json","confirm":True})["operation"]["id"]
for _ in range(60):
    job=api("progress")["operation"]
    assert job["id"]==job_id
    if not job["active"]:
        assert job["ok"],job
        break
    time.sleep(1)
else:raise SystemExit("Operation did not finish")
assert api("state")["status"]["current"]=="/levels/utah/info.json"
PY
grep -F 'Map = "/levels/utah/info.json"' "$dir/server/ServerConfig.toml"
test "$(docker inspect "$target" --format '{{.State.Running}}')" = true
echo "Standalone Docker controller transaction smoke test passed (simulated BeamMP)"
