# round 2
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Done" sleep=4; H welcome; T
ui "tap=Create account" "wait=Your name" "field=0:Alex Smoke" "field=1:Smokes" key=4 sleep=2 "tap=Country" sleep=3 field=0:Irel sleep=2 "tap=Ireland" sleep=3; ui show | grep -q "Close sheet" && ui key=4; H page1; T; ui tap=Continue sleep=3
ui "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1 key=4 sleep=2 checks sleep=1 swipe sleep=1 checks sleep=1; ui "tap=Create account" sleep=20; H after; S 3; T
