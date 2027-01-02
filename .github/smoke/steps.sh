# round 9
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
open_() { ui key=4 sleep=1 key=4 sleep=1 key=4 sleep=2; adb shell am start -W -n com.dossiermd/.MainActivity | grep State; sleep 3; ui "tap=Add something" sleep=3 "tap=$1" sleep=4; H "$1"; S "$2"; T | head -${3:-12}; }
open_ Person 1 40
open_ Reading 2
open_ Medication 3
open_ Supplement 4
open_ Food 5
open_ Workout 6
open_ Event 7
open_ Document 8
open_ "Log sleep" 9
open_ "Cycle day" 10
open_ Intimacy 11
