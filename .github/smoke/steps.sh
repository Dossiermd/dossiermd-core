# round 10
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=Skip for now" sleep=4; H n1; ui show; ui "tap=Scan" sleep=8; H scan; ui show shot=/tmp/r/4.png
adb logcat -d | grep -i "mlkit\|barcode\|camerax" | tail -12 | cut -c1-200
go documents; ui "tap=Letter" sleep=3 "tap=Load PDF" sleep=6; H pdf; ui show shot=/tmp/r/1.png
ui "tap=Review extracted" sleep=5; H review; ui show | head -30
go home; ui tap=More sleep=3; H more; ui show
