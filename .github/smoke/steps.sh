# round 12
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=Scan barcode" sleep=9; H scan; ui show shot=/tmp/r/4.png
adb logcat -d | grep -i "mlkit\|barcode\|camera" | tail -12 | cut -c1-200
grep -v '"route_template"' /tmp/out/server.log | tail -30 | cut -c1-300
