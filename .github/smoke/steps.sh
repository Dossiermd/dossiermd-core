# round 16
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell input swipe 540 600 540 1700 400; sleep 1; ui show | grep -n "EditText"; ui "field=1:500" sleep=1 key=4 sleep=2 "tap=mg" sleep=1; S 1; ui show | grep "500"; ui "tap=Add medication" sleep=6; H saved; S 2; T; ui tap=Today sleep=4; H today; S 3; T
