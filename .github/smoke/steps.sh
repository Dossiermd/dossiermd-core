# round 5
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Open DossierMD" sleep=8; H home; S 1; T
ui tap=Records sleep=4; H records; S 2; T
