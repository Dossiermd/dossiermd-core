# round 15
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "field=0:Vitamin D" sleep=1 key=4 sleep=1 "tap=Dose not known" sleep=1 "tap=Add supplement" sleep=7; H saved; S 1; T | head -20
ui tap=Track sleep=3 "tap=Regimen" sleep=5; H regimen; S 2; T | head -30; ui "tap=Vitamin D" sleep=4; H detail; S 3; T | head -30
ui "tap=history" sleep=4; H hist; S 4; T | head -24
go() { adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 1; ui key=4 sleep=1 tap=$1 sleep=3; [ -n "$3" ] && { adb shell input swipe 540 1600 540 500 500; sleep 1; }; ui "tap=$2" sleep=4; echo "== $2: $(T | head -5 | cut -c1-60 | tr '\n' '|')"; }
go More Calendar; go More Notifications; go More Reports; go More "Family tree"; go More Caregiver; go More Connections; go More "Data quality" x; go More Settings x
go Records Immunisations; go Records "Condition hubs"; go Records "Lab results"; go Records Documents; go Track "All entries"; go Track "All metrics"; go Track Nutrition; go Track Exercise
