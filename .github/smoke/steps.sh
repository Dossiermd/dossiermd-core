# round 2
export DM_ERASURE_LEDGER_DIR=/tmp/erasure-ledger; . .github/smoke/be.env; mkdir -p $DM_ERASURE_LEDGER_DIR
.venv/bin/python -m app.cli reapply-erasures
PYTHONPATH=.github/smoke:. nohup .venv/bin/uvicorn wrap_api:app --host 0.0.0.0 --port 7443 --ssl-keyfile /tmp/tls/s.key --ssl-certfile /tmp/tls/s.pem --no-access-log >/tmp/out/server.log 2>&1 </dev/null &
sleep 15; curl -sk https://127.0.0.1:7443/api/client-policy | head -c 300; tail -3 /tmp/out/server.log | cut -c1-300
ui() { python3 .github/smoke/ui.py "$@"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
H() { echo "=== $1"; }
signup() {
  ui swipe "tap=Create account" "wait=Your name" "field=0:Alex Smoke" key=111 sleep=1 "field=1:Smokes" key=111 sleep=1
  ui "tap=Country" sleep=2 show text=Ireland sleep=2 "tap=Ireland" sleep=2 show
  ui swipe sleep=1 "last2=alex@example.org|Correct-Horse-Battery-9" show swipe sleep=1 checks sleep=1 show shot=/tmp/r/2.png
  ui "tap=Create account" sleep=12 show shot=/tmp/r/3.png
}
adb shell am start -W -n com.dossiermd/.MainActivity; sleep 5
ui "tap=Your own server" sleep=2 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=6
H login; ui show
H signup; signup
H trust; ui "tap=Trust and continue" sleep=5 show shot=/tmp/r/4.png
H signup2; signup
H phrase; ui "tap=written it down" sleep=8 show shot=/tmp/r/5.png
