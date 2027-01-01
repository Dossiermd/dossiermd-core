# round 12
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Manage a condition" sleep=1 "tap=Open DossierMD" sleep=8; H home; S 1; T
adb shell am start -n com.dossiermd/.MainActivity --es nav_route supplements >/dev/null; sleep 5; H regimen; S 2; T
