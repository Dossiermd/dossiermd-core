# round 1
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 6; ui tap=Change sleep=3 "tap=Your own server" sleep=3 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=6; H server; T | head -20; ui "tap=Trust and continue" sleep=5; T | head -12
ui "tap=Done" sleep=4; H welcome; T
ui "tap=Create account" "wait=Your name" "field=0:Alex Smoke" "field=1:Smokes" key=4 sleep=2 "tap=Country" sleep=3 field=0:Irel sleep=2 "tap=Ireland" sleep=3; ui show | grep -q "Close sheet" && ui key=4; H page1; T; ui tap=Continue sleep=3
ui "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1 key=4 sleep=2 checks sleep=1 swipe sleep=1 checks sleep=1; ui "tap=Create account" sleep=20; H after; S 3; T
