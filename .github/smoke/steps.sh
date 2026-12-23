# round 15
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "field=0:71.5" sleep=1 "tap=Save reading" sleep=6 show shot=/tmp/r/2.png
H offline; adb shell svc wifi disable; adb shell svc data disable; adb shell settings put global airplane_mode_on 1; adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state true >/dev/null; sleep 6
ui show
ui "tap=Add something" sleep=3 show shot=/tmp/r/3.png
