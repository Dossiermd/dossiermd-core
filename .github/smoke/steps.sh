# round 12
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
grep() { command grep "$@"; }
ui "tap=Log Reading" sleep=4 show shot=/tmp/r/1.png
adb shell input keyevent 4; sleep 2
go measurements; H measurements; ui show shot=/tmp/r/2.png
go security; H security; ui show shot=/tmp/r/3.png
