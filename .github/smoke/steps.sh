# round 5
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui tap=Done sleep=3 "tap=Create account" sleep=4; H page1; T; S 1
ui "field=0:Alex Smoke" "field=1:Smokes" "tap=Country" sleep=3; T; ui text=Ireland sleep=2; S 2; T; ui "tap=Ireland" sleep=3 tap=Continue sleep=3
ui "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1; T; ui swipe sleep=1 checks sleep=1; S 3; T; ui "tap=Create account" sleep=15; H after; S 4; T
