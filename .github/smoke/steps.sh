# round 4
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui xy=278,950 sleep=5; H picked; ui show shot=/tmp/r/2.png
ui "tap=Upload" sleep=10; H uploaded; ui show shot=/tmp/r/3.png
