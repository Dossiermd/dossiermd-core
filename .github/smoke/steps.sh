# round 6
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "field=0:" key=123 sleep=1; for i in $(seq 20); do adb shell input keyevent 67; done
ui field=0:Ireland sleep=2; S 1; T; ui "tap=Ireland" sleep=1; ui show | grep "'Ireland'"; B=$(ui show | grep "^'Ireland' TextView" | tail -1); echo "$B"
ui show | grep -q "^'Close sheet'" && ui "tap=Ireland" sleep=2; T
