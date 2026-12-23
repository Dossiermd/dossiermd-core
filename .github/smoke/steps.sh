# round 17
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
adb shell svc wifi disable; adb shell svc data disable; adb shell settings put global airplane_mode_on 1; adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state true >/dev/null; sleep 6
ui "tap=Add something" sleep=3 "tap=Reading" sleep=4 "tap=Weight" sleep=2 "field=0:72" sleep=1 show
