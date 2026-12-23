# round 5
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
adb shell input swipe 278 950 278 950 90; sleep 4; H a; ui show | head -8
if ui show | grep -q "FILES IN"; then adb shell input touchscreen swipe 278 950 278 950 900; sleep 2; H long; ui show | head -20; ui "tap=Select" sleep=4; ui "tap=Open" sleep=4; fi
if ui show | grep -q "FILES IN"; then adb shell input keyevent 61 61 61 61 61 20 66; sleep 4; H keys; fi
ui show shot=/tmp/r/2.png; ui "tap=Upload" sleep=10; H uploaded; ui show shot=/tmp/r/3.png
