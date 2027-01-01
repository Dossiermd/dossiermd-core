# round 17
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Not now" sleep=2 "tap=Not now" sleep=2; ui show | grep -iE "due|testomycin"; ui swipe sleep=2; H scrolled; S 1; T
ui show | grep -q "Testomycin" && { ui "tap=Testomycin" sleep=4; H dose; S 2; T; }
