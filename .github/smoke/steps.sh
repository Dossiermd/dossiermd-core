# round 11
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
P=
for i in $(seq 14); do H "step $i"; ui swipe swipe sleep=1; O=$(ui show); echo "$O" | cut -c1-110 | grep -v "^''"; [ "$O" = "$P" ] && break; P=$O
 for b in "Finish" "Skip this step" "Skip step" "Skip" "Skip for now" "Not now" "Next" "Continue"; do echo "$O" | grep -q "^'$b'" && { ui "tap=$b" sleep=3; break; }; done; done
ui shot=/tmp/r/s.png
