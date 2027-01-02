# round 5
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Vitamin D" sleep=4 "tap=Every logged dose" sleep=6; H hist; S 1; T | head -50
