# round 14
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
up() { adb shell input swipe 540 1600 540 700 500; sleep 1; }
ui "tap=Showing Alex Smoke" sleep=3; H sheet; S 1; T | head -14; ui "tap=Mia" sleep=4; H mia; S 2; T | head -5
ui tap=Today sleep=3 "tap=Alex" sleep=3 tap=Track sleep=4 "tap=Journal" sleep=5 tap=Good sleep=1 "tap=+ exercise" sleep=1; up; ui "tap=Save today" sleep=6; H saved; S 3; T
ui key=4 sleep=2 "tap=Add something" sleep=3 "tap=Supplement" sleep=4 tap=Custom sleep=2; H custom; S 4; T
