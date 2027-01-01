#!/usr/bin/env bash
set -euo pipefail
image="${1:-beammp-map-garage:ci}"
dir=$(mktemp -d)
name="map-garage-smoke-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$dir"' EXIT
mkdir "$dir/resources" "$dir/data"
docker run -d --name "$name" --user "$(id -u):$(id -g)" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges   -e DEMO_MODE=1 -e ADMIN_PASSWORD=demo-test-admin-only -e FAMILY_PASSWORD=demo-test-family-only   -v "$dir/resources:/resources" -v "$dir/data:/data" -p 127.0.0.1::8080 "$image" >/dev/null
port=$(docker port "$name" 8080/tcp | cut -d: -f2)
python3 - "$port" <<'PY'
import sys,time,json,urllib.request,http.cookiejar
base="http://127.0.0.1:"+sys.argv[1]
client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
for _ in range(30):
    try:
        with client.open(base,timeout=2) as r:
            assert r.status==200
        break
    except OSError:time.sleep(1)
else:raise SystemExit("Container did not start")
def api(path,data=None):
    req=urllib.request.Request(base+"/api/"+path,data=None if data is None else json.dumps(data).encode(),headers={"Content-Type":"application/json","X-Map-Manager":"1"})
    with client.open(req,timeout=10) as r:return json.load(r)
assert api("login",{"user":"family","password":"demo-test-family-only"})["role"]=="family"
assert api("state")["demo"]
job_id=api("profile",{"map":"/levels/demo_circuit/info.json","mods":[],"apply":True,"confirm":True})["operation"]["id"]
for _ in range(60):
    job=api("progress")["operation"]
    assert job["id"]==job_id
    if not job["active"]:
        assert job["ok"],job
        break
    time.sleep(1)
else:raise SystemExit("Operation did not finish")
assert api("state")["status"]["current"]=="/levels/demo_circuit/info.json"
print("Non-root read-only Docker demo smoke test passed")
PY
