# round 3
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Open DossierMD" sleep=8 tap=Records sleep=4
ui "tap=Medical history" sleep=5; H history; S 1; T
ui "tap=Add a condition" sleep=3; H addcond; S 2; T | head -30
ui "field=0:Asthma" sleep=1 key=4 sleep=1; S 3; ui show | grep -iE "save|add" ; ui "tap=Save" sleep=5; H saved; S 4; T | head -40
ui "tap=Asthma" sleep=4; H record; S 5; T | head -40; ui key=4 sleep=3; H back; S 6; T | head -30
