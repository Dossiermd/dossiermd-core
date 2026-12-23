ui() { python3 .github/smoke/ui.py "$@"; }
adb shell am start -W -n com.dossiermd/.MainActivity; sleep 5
ui show shot=/tmp/out/1.png "tap=Your own server" sleep=2 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=5
echo "=== login"; ui show swipe "tap=Create account" sleep=4
echo "=== signup"; ui show "field=0:Alex Smoke" key=111 "field=1:Smokes" key=111 show
ui tap=Country sleep=2 show text=Ireland sleep=2 show
