# round 3
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 5
ui "tap=Not now" sleep=2 "tap=Not now" sleep=2 swipe sleep=2; H today; S 1; T
ui "tap=Vitamin D ·" sleep=3; H "1 due row, warm"; S 2; T | head -14; ui key=4 sleep=2
touch /tmp/slow_members; adb shell am force-stop com.dossiermd; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 2; ui swipe "tap=Vitamin D ·" sleep=1; H "2 due row, cold start, people slow"; S 3; T | head -14; sleep 6; H "2b later"; S 4; T | head -14; ui key=4 sleep=2
rm /tmp/slow_members; H "before ticking"; T | grep -i "vitamin\|due\|taken"
ui "tap=Log dose · Vitamin D" sleep=1 "tap=Vitamin D ·" sleep=2; H "3 row just after its circle"; S 5; T | head -14; ui key=4 sleep=7
ui "tap=Vitamin D ·" sleep=3; H "4 logged row"; S 6; T | head -14
