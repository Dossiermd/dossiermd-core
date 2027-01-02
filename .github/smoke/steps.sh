# round 11
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Add something" sleep=3 "tap=Person" sleep=4 "tap=Relation picker" sleep=3 "tap=Child" sleep=3
ui "field=0:Mia Smoke" sleep=1 key=4 sleep=1 "tap=Female" sleep=1 "tap=Unknown" sleep=1 "tap=Year only" sleep=1; S 1; T | sed -n 8,20p
ui key=4 sleep=2; H backpressed; S 2; T | head -14
