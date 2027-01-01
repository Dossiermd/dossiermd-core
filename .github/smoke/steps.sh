# round 22
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
O() { adb shell am force-stop com.dossiermd; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 3; ui "tap=Add something" sleep=2 "tap=$1" sleep=4; H "$1"; T | head -${2:-16}; }
O "Supplement"; S 1; O "Food" 14; S 2; O "Workout" 14; S 3; O "Event"; S 4; O "Document"; S 5; O "Person" 30; S 6; O "Log sleep"; S 7; O "Cycle day"; S 8
