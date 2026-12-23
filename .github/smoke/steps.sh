# round 9
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=written it down" sleep=8 show
for i in 1 2 3 4 5 6 7 8 9 10; do H "step $i"; O=$(ui show); echo "$O" | cut -c1-90 | grep -v "^''"
 for b in "Finish" "Skip step" "Skip" "Not now" "Next" "Continue"; do echo "$O" | grep -q "^'$b'" && { ui "tap=$b" sleep=4; break; }; done
 echo "$O" | grep -q "Skip\|Next\|Finish\|Not now\|Continue" || break; done
ui shot=/tmp/r/s.png
