# round 2
S() { adb exec-out screencap -p > /tmp/r/$1.png; }
for i in $(seq 20); do adb shell am force-stop com.dossiermd; adb logcat -b crash -c; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 3
 echo "start $i crashes: $(adb logcat -d -b crash | grep -c 'FATAL EXCEPTION')"; done
for i in 1 2 3 4; do adb shell pm clear com.dossiermd; adb logcat -b crash -c; adb shell am start -W -n com.dossiermd/.MainActivity >/dev/null; sleep 4; echo "fresh $i crashes: $(adb logcat -d -b crash | grep -c 'FATAL EXCEPTION')"; done
S 1
