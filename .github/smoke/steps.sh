# round 7
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell am start -W -n com.dossiermd/.MainActivity | grep State; sleep 7; H launch; S 0; T | head -30
ui tap=More sleep=4; H more; S 1; T
ui "tap=Journal" sleep=5; H journal; S 2; T
