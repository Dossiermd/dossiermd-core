# round 14
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=Back" sleep=3; H a; ui show | head -6; ui "tap=Retry preview" "tap=Load PDF" sleep=7; H pdf; ui show shot=/tmp/r/1.png | head -12
ui "tap=Retry preview" sleep=6; ui "tap=Open" sleep=6; H open; ui show shot=/tmp/r/3.png | head -12
grep "request failed" /tmp/out/server.log | cut -c1-120
