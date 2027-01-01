# round 13
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui tap=Track sleep=4; H track; S 1; T; ui "tap=Add something" sleep=3; H add; S 2; T
