# round 3
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell input keyevent 4; adb shell am force-stop com.dossiermd; adb shell am start -W -n com.dossiermd/.MainActivity | grep State; sleep 6; H launch; T
ui swipe sleep=1 "tap=Your own server" sleep=2 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=6; H server; S 2; T
ui swipe sleep=1 "tap=Create account" "wait=Your name" "field=0:Alex Smoke" "field=1:Smokes" "tap=Country" sleep=3 text=Ireland sleep=2; S 3a; ui "tap=Ireland" sleep=3; H page1; S 3; T
ui "tap=Continue" sleep=3 "field=0:alex@example.org" sleep=1 "field=1:Violet-Tundra-Kettle-92" sleep=1 swipe sleep=1 checks sleep=1; H page2; S 4; T
ui "tap=Create account" sleep=15; H after; S 5; T
