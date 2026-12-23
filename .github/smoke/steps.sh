# round 4
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
signup() {
  ui "field=0:Alex Smoke" "field=1:Smokes" swipe sleep=1 "tap=Country picker" sleep=2 show text=Ireland sleep=2
  ui show; ui "tap=Ireland" sleep=2 swipe sleep=1 "last2=alex@example.org|Violet-Tundra-Kettle-92" checks sleep=1 show "tap=Create account" sleep=12 show shot=/tmp/r/s.png
}
ui swipe=; adb shell input swipe 540 600 540 1900 300; sleep 1
H signup; signup
H trust; ui "tap=Trust and continue" sleep=8 show shot=/tmp/r/4.png
