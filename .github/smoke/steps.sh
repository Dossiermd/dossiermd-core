# round 10
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui key=4 sleep=1 key=4 sleep=1 key=4 sleep=2; adb shell am start -W -n com.dossiermd/.MainActivity | grep State; sleep 3
ui "tap=Add something" sleep=3 "tap=Person" sleep=4 "tap=Relation picker" sleep=3; H relation; S 1; T | head -25
ui "tap=Child" sleep=3; ui show | grep -q "Full name" || ui "tap=Son" sleep=3; T | head -12
ui "field=0:Mia Smoke" sleep=1 key=4 sleep=1 "tap=Female" sleep=1 "tap=Unknown" sleep=1 checks sleep=1; S 2; ui "tap=Add person" sleep=7; H added; S 3; T | head -40
ui key=4 sleep=2 tap=Track sleep=4; H track; S 4; T | head -12
