# round 7
ui() { python3 .github/smoke/ui.py "$@"; }
T() { ui show | grep -v "^''" | cut -c1-120; }
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
H() { echo "=== $1"; }
adb shell pm enable com.google.android.inputmethod.latin; adb shell ime enable com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME; adb shell ime set com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME
adb shell input keyevent 4; sleep 1; ui show | grep -q "Close sheet" && adb shell input keyevent 4; sleep 2; ui tap=Country sleep=3; B=$(ui show | grep EditText | tail -1); echo "$B"; ui field=0: sleep=3; S 1; T; adb shell input text Irel; sleep 3; S 2; T; adb shell dumpsys window | grep -iE "ime.*frame|InsetsSource type=ITYPE_IME|mSoftInputMode|adjust" | head -12
