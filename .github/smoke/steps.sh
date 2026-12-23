# round 7
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
ui "tap=Create account" "wait=Your name" "field=0:Alex Smoke" "field=1:Smokes" swipe sleep=1 "tap=Country picker" sleep=2 text=Ireland sleep=2
ui xy=540,746 sleep=2 swipe sleep=1 "last2=alex@example.org|Violet-Tundra-Kettle-92" checks sleep=1 show "tap=Create account" sleep=20
H after; ui show shot=/tmp/r/s.png
ui checks "tap=written it down" sleep=10
H phrase; ui show shot=/tmp/r/4.png
