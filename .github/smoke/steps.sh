# round 10
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
n=0; adb install -r /tmp/app2.apk; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 6
ui "tap=Create account" sleep=4 "field=0:Alex Smoke" "field=1:Smokes" key=4 sleep=2 "tap=Country" sleep=3 field=0:Irel sleep=2 "tap=Ireland" sleep=3; ui show | grep -q "Close sheet" && ui key=4; T; ui tap=Continue sleep=3
ui "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1 key=4 sleep=2 checks sleep=1 swipe sleep=1 checks sleep=1; S 2; ui "tap=Create account" sleep=20; H after; S 3; T
