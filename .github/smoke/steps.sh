# round 9
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
ui "tap=Trust and continue" sleep=5; T | head -5
id=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/53210898609/artifacts" --jq '.artifacts[0].id'); gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/$id/zip" > /tmp/apk2.zip; rm -rf /tmp/apk2; mkdir /tmp/apk2; unzip -q /tmp/apk2.zip -d /tmp/apk2
BT=$(ls -d "$ANDROID_HOME"/build-tools/* | tail -1)
"$BT/zipalign" -f -P 16 4 /tmp/apk2/app-release-unsigned.apk /tmp/app2.apk && "$BT/apksigner" sign --ks /tmp/k.jks --ks-pass pass:smokepass /tmp/app2.apk
C() { n=0; for i in $(seq $2); do adb shell am force-stop com.dossiermd; adb logcat -b crash -c; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 2; adb logcat -d -b crash | grep -q 'FATAL EXCEPTION' && { n=$((n+1)); adb logcat -d -b crash | grep -m1 -A3 FATAL | cut -c1-200; adb logcat -d -b crash | grep -m1 "com.dossiermd\.[a-z]*\.[A-Z]" | cut -c1-200; }; done; echo "$1: $n of $2 starts crashed"; }
C old 60; adb install -r /tmp/app2.apk; C new 60; S 1
