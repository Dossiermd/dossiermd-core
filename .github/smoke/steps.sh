# round 3
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=Show roots" sleep=2 "tap=Downloads" sleep=3; H dl; ui show; ui "tap=letter.pdf" sleep=5; H picked; ui show shot=/tmp/r/2.png
ui "tap=Upload" sleep=10; H uploaded; ui show shot=/tmp/r/3.png; ui "tap=letter.pdf" sleep=6; H opened; ui show shot=/tmp/r/4.png
