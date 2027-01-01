# round 4
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell input keyevent 4; sleep 2; ui tap=Change sleep=3; T; ui "tap=Your own server" sleep=3; T; ui field=0:10.0.2.2:7443 sleep=1; S 1; ui tap=Connect sleep=6; H server; S 2; T
ui "tap=Create account" sleep=4; H page1; T; S 3
ui "field=0:Alex Smoke" "field=1:Smokes" "tap=Country" sleep=3; T; ui text=Ireland sleep=2; S 4; ui "tap=Ireland" sleep=3; T
