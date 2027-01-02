# round 8
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui tap=Track sleep=4; H track; S 1; T
ui swipe sleep=2; H track2; T; ui "tap=Journal" sleep=5; H journal; S 2; T
ui tap=More sleep=3 "tap=People" sleep=5; H people; S 3; T; ui "tap=Add" sleep=4; H addperson; S 4; T
