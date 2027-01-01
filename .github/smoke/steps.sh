# round 21
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
id=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/53213332729/artifacts" --jq '.artifacts[0].id'); gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/$id/zip" > /tmp/apk3.zip; rm -rf /tmp/apk3; mkdir /tmp/apk3; unzip -q /tmp/apk3.zip -d /tmp/apk3
BT=$(ls -d "$ANDROID_HOME"/build-tools/* | tail -1)
"$BT/zipalign" -f -P 16 4 /tmp/apk3/app-release-unsigned.apk /tmp/app3.apk && "$BT/apksigner" sign --ks /tmp/k.jks --ks-pass pass:smokepass /tmp/app3.apk
adb install -r /tmp/app3.apk
n=0; ok=0; for i in $(seq 60); do adb shell am force-stop com.dossiermd; adb logcat -b crash -c; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 2; adb shell pidof com.dossiermd >/dev/null && ok=$((ok+1)); adb logcat -d -b crash | grep -q 'FATAL EXCEPTION' && { n=$((n+1)); adb logcat -d -b crash | grep -m1 -A6 FATAL | cut -c1-200; }; done; echo "new: $n of 60 starts crashed, $ok running after 2s"; S 1; T | head -8
