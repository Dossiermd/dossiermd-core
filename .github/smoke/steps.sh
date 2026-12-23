# round 6
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
. .github/smoke/be.env; export DM_PARSER_SANDBOX=false DM_EXPORT_DIR=/tmp/exports
kill $(ss -ltnp | sed -n 's/.*:7443.*pid=\([0-9]*\).*/\1/p'); sleep 3
PYTHONPATH=.github/smoke:. nohup .venv/bin/uvicorn wrap_api:app --host 0.0.0.0 --port 7443 --ssl-keyfile /tmp/tls/s.key --ssl-certfile /tmp/tls/s.pem --no-access-log >>/tmp/out/server.log 2>&1 </dev/null &
sleep 25
ui "tap=Retry" sleep=8; H up; ui show | head -30; ui "tap=Upload" sleep=6; H uploaded; ui show shot=/tmp/r/3.png
