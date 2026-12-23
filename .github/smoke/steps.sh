# round 10
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui checks sleep=1 "tap=I understand — continue" sleep=6
P=
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14; do H "step $i"; O=$(ui show); echo "$O" | cut -c1-90 | grep -v "^''"; [ "$O" = "$P" ] && break; P=$O
 for b in "Finish" "Skip step" "Skip" "Skip for now" "Not now" "Next" "Continue"; do echo "$O" | grep -q "^'$b'" && { ui "tap=$b" sleep=3; break; }; done; done
ui shot=/tmp/r/s.png
