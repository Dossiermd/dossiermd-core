# round 8
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=Country picker" sleep=2 text=Ireland sleep=2
ui "tap=Ireland" sleep=2 "last2=alex@example.org|Violet-Tundra-Kettle-92" checks sleep=1 show "tap=Create account" sleep=20
H after; ui show shot=/tmp/r/s.png
