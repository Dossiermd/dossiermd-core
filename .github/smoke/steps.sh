# round 3
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Trust and continue" sleep=15; H trusted; S 1; T
ui "tap=written it down" sleep=4; P=
for i in $(seq 16); do H "step $i"; ui checks >/dev/null; O=$(ui show); echo "$O" | grep -v "^''" | cut -c1-110 | head -14; [ "$O" = "$P" ] && { ui swipe sleep=1; }; P=$O; S w$i
 for b in "I understand — continue" "Finish" "Skip this step" "Skip step" "Skip" "Skip for now" "Not now" "Next" "Continue" "Done"; do echo "$O" | grep -q "^['\"]$b['\"]" && { ui "tap=$b" sleep=4; continue 2; }; done; done
H home; S home; T
