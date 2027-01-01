# round 14
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui tap=Medication sleep=4; H form; S 1; T; ui swipe sleep=1; H form2; S 2; T
