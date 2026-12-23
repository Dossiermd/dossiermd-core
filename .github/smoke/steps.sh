# round 16
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=Reading" sleep=5 
ui show; ui "field=0:72" sleep=1 "tap=Save reading" sleep=8 show shot=/tmp/r/2.png
H reconnect; adb shell settings put global airplane_mode_on 0; adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state false >/dev/null; adb shell svc wifi enable; adb shell svc data enable; sleep 25
ui show shot=/tmp/r/3.png; go measurements; ui show; tail -400 /tmp/out/server.log | command grep '"POST"' | command grep measurements | cut -c1-120
