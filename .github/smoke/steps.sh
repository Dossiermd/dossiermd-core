# round 5
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui xy=117,1503 sleep=2 xy=117,1678 sleep=2 show "tap=Create account" sleep=15 show shot=/tmp/r/s.png
H trust; ui "tap=Trust and continue" sleep=10 show shot=/tmp/r/4.png
