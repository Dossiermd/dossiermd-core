# round 14
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
adb shell settings put global airplane_mode_on 0; adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state false >/dev/null; adb shell svc wifi enable; adb shell svc data enable; sleep 8
go measurements; H online; ui show "tap=Log a reading" sleep=5 show shot=/tmp/r/1.png
ui "field=0:128" "field=1:82" sleep=1 "tap=Save reading" sleep=6 show shot=/tmp/r/2.png
