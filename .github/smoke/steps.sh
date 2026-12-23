# round 7
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
. .github/smoke/be.env; export DM_PARSER_SANDBOX=false DM_EXPORT_DIR=/tmp/exports
P=$(pgrep -f 'uvicorn wrap_api:app'); echo "pid $P"; kill $P; sleep 4; pgrep -f 'uvicorn wrap_api:app' && kill -9 $P
PYTHONPATH=.github/smoke:. nohup .venv/bin/uvicorn wrap_api:app --host 0.0.0.0 --port 7443 --ssl-keyfile /tmp/tls/s.key --ssl-certfile /tmp/tls/s.pem --no-access-log >/tmp/out/server.log 2>&1 </dev/null &
sleep 25; tail -3 /tmp/out/server.log | cut -c1-200
ui "tap=Retry" sleep=8; H up; ui show | grep -v "TextView \[185" ; ui "tap=Upload" sleep=6; H uploaded; ui show shot=/tmp/r/3.png
