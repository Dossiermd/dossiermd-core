# round 19
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Every logged dose" sleep=5; H history; S 1; T; ui show | grep -iE "^'(1 year|All time|Range|3 months)" ; ui swipe sleep=1; S 2; T; adb shell input keyevent 4; sleep 2
ui "tap=Dose, schedule" sleep=4; H edit; S 3; T | head -30; adb shell input keyevent 4; sleep 2; H back; T | head -8
