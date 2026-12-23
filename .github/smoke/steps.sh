# round 13
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui show >/dev/null
adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 2
H online; go measurements; ui "tap=Log a reading" sleep=3 "field=0:128" "field=1:82" sleep=1 "tap=Save reading" sleep=6 show shot=/tmp/r/1.png
H offline; adb shell svc wifi disable; adb shell svc data disable; adb shell settings put global airplane_mode_on 1; adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state true >/dev/null; sleep 5
go today; ui "tap=Log Reading" sleep=3 "field=0:131" "field=1:85" sleep=1 "tap=Save reading" sleep=10 show shot=/tmp/r/2.png
go measurements; H offline-list; ui show shot=/tmp/r/3.png
