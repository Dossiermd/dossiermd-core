# round 19
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
adb shell svc wifi disable; adb shell svc data disable; adb shell settings put global airplane_mode_on 1; adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state true >/dev/null; sleep 6
ui "tap=Add something" sleep=3 "tap=Reading" sleep=4 "tap=Weight" sleep=2 "field=0:170" sleep=1 "tap=Save reading" sleep=8; H saved; ui show shot=/tmp/r/2.png
command grep -c 'measurements", "status": 201' /tmp/out/server.log
H reconnect; adb shell settings put global airplane_mode_on 0; adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state false >/dev/null; adb shell svc wifi enable; adb shell svc data enable; sleep 30
go measurements; ui show shot=/tmp/r/3.png
command grep -c 'measurements", "status": 201' /tmp/out/server.log
