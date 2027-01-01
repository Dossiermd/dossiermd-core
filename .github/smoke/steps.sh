# round 20
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell am force-stop com.dossiermd; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 4
ui "tap=Add something" sleep=3; H add; S 1; T; ui "tap=Reading" sleep=4; H reading; S 2; T | head -40
