# round 4
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Create account" "wait=Your name" "field=0:Alex Smoke" "field=1:Smokes" key=4 sleep=2 "tap=Country" sleep=3 field=0:Irel sleep=2 "tap=Ireland" sleep=3; ui show | grep -q "Close sheet" && ui key=4; H page1; T; ui tap=Continue sleep=3
ui "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1 key=4 sleep=2 checks sleep=1 swipe sleep=1 checks sleep=1; ui "tap=Create account" sleep=20; H after; S 3; T
ui "tap=written it down" sleep=4; P=
for i in $(seq 16); do H "step $i"; ui checks >/dev/null; O=$(ui show); echo "$O" | grep -v "^''" | cut -c1-110 | head -14; [ "$O" = "$P" ] && { ui swipe sleep=1; }; P=$O; S w$i
 for b in "I understand — continue" "Finish" "Skip this step" "Skip step" "Skip" "Skip for now" "Not now" "Next" "Continue" "Done"; do echo "$O" | grep -q "^['\"]$b['\"]" && { ui "tap=$b" sleep=4; continue 2; }; done; done
H home; S home; T
