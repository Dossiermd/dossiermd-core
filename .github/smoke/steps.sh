# round 12
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Add something" sleep=3 "tap=Person" sleep=4 "tap=Relation picker" sleep=3 "tap=Child" sleep=3
ui "field=0:Mia Smoke" sleep=1 key=4 sleep=1 "tap=Female" sleep=1 xy=685,1108 sleep=1 swipe sleep=1 swipe sleep=1; ui "tap=I'm recording health" sleep=1; S 1; T | tail -12; ui "tap=Add Mia" sleep=8; H added; S 2; T | head -30
ui key=4 sleep=2 tap=Track sleep=4; H track; S 3; T | head -8; ui "tap=Alex Smoke" sleep=3; H switcher; S 4; T | head -24
ui "tap=Mia Smoke" sleep=4; H mia; S 5; T | head -12
