# round 15
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui tap=Custom sleep=2; H custom; S 1; T; ui "field=0:Testomycin" sleep=1 key=4 sleep=2; H named; S 2; T; ui swipe sleep=1; S 3; T
