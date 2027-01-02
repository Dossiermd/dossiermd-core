# round 4
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Add something" sleep=3 "tap=Supplement" sleep=4 tap=Custom sleep=2 "field=0:Vitamin D" sleep=1 key=4 sleep=1 "tap=Dose not known" sleep=1 "tap=Add supplement" sleep=7; H list; T | sed -n 8,22p
ui tap=Today sleep=6; H today; S 1; T | head -45
ui tap=Track sleep=3 "tap=Regimen" sleep=4 "tap=Supplements" sleep=4 "tap=Log dose" sleep=5; H logged; S 2; T | sed -n 8,40p
ui "tap=Vitamin D" sleep=4; H detail; S 3; T | head -50; ui "tap=istory" sleep=5; H hist; S 4; T | head -50
ui key=4 sleep=2 key=4 sleep=2; H back; T | head -4
