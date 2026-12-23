# round 13
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui tap=Cancel sleep=1 key=4 sleep=1 key=4 sleep=1 tap=Records sleep=3 "tap=Documents" sleep=4 "tap=Letter" sleep=3 "tap=Load PDF" sleep=7; H pdf; ui show shot=/tmp/r/1.png
ui "tap=Retry preview" sleep=7; H pdf2; ui show shot=/tmp/r/2.png; ui "tap=Open" sleep=6; H open; ui show shot=/tmp/r/3.png
grep "request failed" /tmp/out/server.log | cut -c1-120
