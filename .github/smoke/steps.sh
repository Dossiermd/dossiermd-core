# round 3
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
adb shell pm disable-user --user 0 com.google.android.inputmethod.latin; adb shell pm clear com.dossiermd
BT=$(ls -d "$ANDROID_HOME"/build-tools/* | tail -1)
id=$(gh api "repos/$GITHUB_REPOSITORY/actions/artifacts?name=tmp-apk" --jq '.artifacts[0].id')
gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/$id/zip" > /tmp/apk.zip && unzip -qo /tmp/apk.zip -d /tmp/apk; ls -l /tmp/apk
"$BT/zipalign" -f -P 16 4 /tmp/apk/app-release-unsigned.apk /tmp/app.apk && "$BT/apksigner" sign --ks /tmp/k.jks --ks-pass pass:smokepass /tmp/app.apk; adb install -r /tmp/app.apk
adb shell am start -W -n com.dossiermd/.MainActivity; sleep 5
ui swipe sleep=1 "tap=Your own server" sleep=2 field=0:10.0.2.2:7443 sleep=1 tap=Connect sleep=6
H login; ui show swipe swipe sleep=1 "tap=Create account" "wait=Your name"
H form; ui show shot=/tmp/r/1.png swipe sleep=1 show shot=/tmp/r/2.png swipe sleep=1 show
