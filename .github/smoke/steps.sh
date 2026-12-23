# round 11
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui tap=People sleep=4 "tap=Alex" sleep=6; H person; ui show shot=/tmp/r/3.png | head -40
ui key=4 sleep=1 key=4 sleep=1 tap=Records sleep=3 "tap=Documents" sleep=4 "tap=Letter" sleep=3 "tap=541 B" sleep=1 "tap=Load PDF" sleep=6; H pdf; ui show shot=/tmp/r/1.png
ui "tap=Review extracted" sleep=5; H review; ui show | head -30
go nutrition; ui "tap=Add to Breakfast" sleep=4; H food; ui show; ui "tap=Scan" sleep=8; H scan; ui show shot=/tmp/r/4.png
adb logcat -d | grep -i "mlkit\|barcode\|camerax" | tail -12 | cut -c1-200
