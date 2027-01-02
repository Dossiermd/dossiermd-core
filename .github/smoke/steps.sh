# round 2
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui tap=Continue sleep=3 "tap=Open DossierMD" sleep=7 tap=Continue sleep=3 "tap=Open DossierMD" sleep=7; H opened; S 0; T | head -20
ui "tap=Add something" sleep=3 "tap=Supplement" sleep=4 tap=Custom sleep=2 "field=0:Vitamin D" sleep=1 key=4 sleep=1 "tap=Dose not known" sleep=1 "tap=Add supplement" sleep=7; H list; T | sed -n 1,22p
ui tap=Today sleep=6; H today; S 1; T | head -45
ui "tap=Vitamin D" sleep=4; H "due row tapped"; S 2; T | head -30
ui key=4 sleep=2; H back; T | head -6
