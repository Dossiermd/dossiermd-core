# round 18
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Taken now" sleep=5; H taken; S 1; T | head -24
adb shell input keyevent 4; sleep 1; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 2; ui tap=Track sleep=3 tap=Regimen sleep=4; ui show | grep -i testo; ui "tap=Testomycin" sleep=4; H detail; S 2; T; ui swipe sleep=2; S 3; H detail2; T
