# round 8
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Ireland" sleep=3; T; ui show | grep -q "^'Continue'" || ui key=4 sleep=2; ui tap=Continue sleep=3
ui "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1; adb shell input keyevent 4; sleep 2; ui checks sleep=1; S 1; T; ui swipe sleep=1 checks sleep=1; S 2; ui "tap=Create account" sleep=15; H after; S 3; T
