# round 9
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui tap=Cancel sleep=2 "tap=Letter" sleep=2; H d1; ui show shot=/tmp/r/1.png; ui "tap=541 B" sleep=6; H d2; ui show shot=/tmp/r/2.png
adb shell am force-stop com.dossiermd; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 9; H restart; ui show | head -14
go people; H people; ui show | head -30; ui "tap=Alex" sleep=5; H person; ui show shot=/tmp/r/3.png
adb shell pm grant com.dossiermd android.permission.CAMERA; go nutrition; H nutrition; ui show; ui "tap=Scan barcode" sleep=8; H scan; ui show shot=/tmp/r/4.png
adb logcat -d | grep -i "mlkit\|barcode" | tail -15 | cut -c1-200
