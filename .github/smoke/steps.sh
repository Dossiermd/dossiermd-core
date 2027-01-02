# round 13
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
up() { adb shell input swipe 540 1600 540 700 500; sleep 1; }
ui "tap=Add something" sleep=3 "tap=Person" sleep=4 "tap=Relation picker" sleep=3 "tap=Child" sleep=3
ui "field=0:Mia Smoke" sleep=1 key=4 sleep=1 "tap=Female" sleep=1 xy=685,1108 sleep=1; up; up; ui "tap=I'm recording health" sleep=1; S 1; T | tail -8; ui "tap=Add Mia" sleep=8; H added; S 2; T | head -30
ui tap=Today sleep=4; H today; S 3; T | head -12; ui tap=Track sleep=4; H track; S 4; T | head -9
