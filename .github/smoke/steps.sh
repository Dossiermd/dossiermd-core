# round 1
ui() { python3 .github/smoke/ui.py "$@"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
H() { echo "=== $1"; }
signup() {
  ui swipe "tap=Create account" "wait=Your name" "field=0:Alex Smoke" key=111 sleep=1 "field=1:Smokes" key=111 sleep=1
  ui "tap=Country" sleep=2 show text=Ireland sleep=2 "tap=Ireland" sleep=2 show
  ui swipe sleep=1 "last2=alex@example.org|Correct-Horse-Battery-9" show swipe sleep=1 checks sleep=1 show shot=/tmp/r/2.png
  ui "tap=Create account" sleep=12 show shot=/tmp/r/3.png
}
adb shell am start -W -n com.dossiermd/.MainActivity; sleep 5
ui "tap=Your own server" sleep=2 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=6
H login; ui show
H signup; signup
H trust; ui "tap=Trust and continue" sleep=5 show shot=/tmp/r/4.png
H signup2; signup
H phrase; ui "tap=written it down" sleep=8 show shot=/tmp/r/5.png
