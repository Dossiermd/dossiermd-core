# round 1
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 6; ui tap=Change sleep=3 "tap=Your own server" sleep=3 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=6; H server; T | head -20; ui "tap=Trust and continue" sleep=5; T | head -12
ui "tap=Done" sleep=4; H welcome; T
ui "tap=Create account" "wait=Your name" "field=0:Alex Smoke" "field=1:Smokes" key=4 sleep=2 "tap=Country" sleep=3 field=0:Irel sleep=2 "tap=Ireland" sleep=3; ui show | grep -q "Close sheet" && ui key=4; H page1; T; ui tap=Continue sleep=3
ui "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1 key=4 sleep=2 checks sleep=1 swipe sleep=1 checks sleep=1; ui "tap=Create account" sleep=20; H after; S 3; T
ui "tap=Trust and continue" sleep=15; H trusted; S 1; T
ui "tap=written it down" sleep=4; P=
for i in $(seq 16); do H "step $i"; ui checks >/dev/null; O=$(ui show); echo "$O" | grep -v "^''" | cut -c1-110 | head -14; [ "$O" = "$P" ] && { ui swipe sleep=1; }; P=$O; S w$i
 for b in "I understand — continue" "Finish" "Skip this step" "Skip step" "Skip" "Skip for now" "Not now" "Next" "Continue" "Done"; do echo "$O" | grep -q "^['\"]$b['\"]" && { ui "tap=$b" sleep=4; continue 2; }; done; done
H home; S home; T
ui "tap=Add something" sleep=3 "tap=Supplement" sleep=4 tap=Custom sleep=2 "field=0:Vitamin D" sleep=1 key=4 sleep=1 "tap=Dose not known" sleep=1 "tap=Add supplement" sleep=7; H list; T | sed -n 1,22p
ui tap=Today sleep=6; H today; S 1; T | head -45
ui "tap=Vitamin D" sleep=4; H "due row tapped"; S 2; T | head -30
ui key=4 sleep=2; H back; T | head -6
