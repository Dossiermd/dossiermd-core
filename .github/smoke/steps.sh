# round 1
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
for i in $(adb shell ime list -s | tr -d '\r'); do adb shell pm disable-user --user 0 ${i%%/*}; done
adb shell am start -W -n com.dossiermd/.MainActivity; sleep 5
ui swipe sleep=1 "tap=Your own server" sleep=2 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=6
signup() {
  ui swipe swipe sleep=1 "tap=Create account" "wait=Your name" "field=0:Alex Smoke" "field=1:Smokes" swipe sleep=1 "tap=Country picker" sleep=2 text=Ireland sleep=2
  ui "tap=Ireland" sleep=2 swipe sleep=1 "last2=alex@example.org|Violet-Tundra-Kettle-92" checks sleep=1 "tap=Create account" sleep=18
}
signup; ui "tap=Trust and continue" sleep=8; signup
ui "tap=written it down" sleep=8 checks sleep=1 "tap=I understand — continue" sleep=6
for i in 1 2 3 4 5; do ui swipe swipe sleep=1 "tap=Skip step" sleep=2; done; ui swipe swipe "tap=Next" sleep=2 swipe "tap=Finish" sleep=3 "tap=Not now" sleep=2 show
