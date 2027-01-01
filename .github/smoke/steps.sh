# round 1
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-110; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
curl -sk https://localhost:7443/health/ready; echo
adb shell am start -W -n com.dossiermd/.MainActivity; sleep 12; H launch; S 1; T
ui "tap=Create account" sleep=5; H create; S 2; T
ui "tap=server" sleep=4; H server; S 3; T
