#!/usr/bin/env bash
# TEMPORARY, never merged: drives the shrunk release APK on an emulator against a local server.
set -uo pipefail
export ANDROID_AVD_HOME=/tmp/avd; mkdir -p /tmp/out /tmp/tls /tmp/avd; cd "$GITHUB_WORKSPACE"
echo 'KERNEL=="kvm", GROUP="kvm", MODE="0666", OPTIONS+="static_node=kvm"' | sudo tee /etc/udev/rules.d/99-kvm.rules >/dev/null
sudo udevadm control --reload-rules; sudo udevadm trigger --name-match=kvm
export PATH="$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"
SM=$(ls -d "$ANDROID_HOME"/cmdline-tools/*/bin | tail -1)
(yes | "$SM/sdkmanager" "system-images;android-30;google_apis;x86_64" emulator >/tmp/out/sdk.log 2>&1
 echo no | "$SM/avdmanager" create avd -p /tmp/avd/smoke.avd -n smoke -k "system-images;android-30;google_apis;x86_64" -d pixel_4 >/tmp/out/avd.log 2>&1) &
IMG=$!
python3 -m pip -q install uv==0.12.12
uv venv -q --python 3.14 .venv
uv sync -q --locked --only-group build && uv sync -q --locked --extra dev --extra s3 --group build --no-build-isolation
. .github/smoke/be.env
.venv/bin/python -m app.cli migrate
.venv/bin/python -m app.cli reapply-erasures
( cd /tmp/tls
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -keyout ca.key -out ca.pem -subj "/CN=smoke CA"
openssl req -newkey rsa:2048 -nodes -keyout s.key -out s.csr -subj "/CN=10.0.2.2"
printf 'subjectAltName=IP:10.0.2.2,DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\n' > e
openssl x509 -req -in s.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 30 -extfile e -out s.pem ) 2>/dev/null
PYTHONPATH=.github/smoke:. .venv/bin/uvicorn wrap_api:app --host 0.0.0.0 --port 7443 --ssl-keyfile /tmp/tls/s.key --ssl-certfile /tmp/tls/s.pem --no-access-log >/tmp/out/server.log 2>&1 &
wait $IMG
emulator -avd smoke -no-window -no-audio -no-boot-anim -gpu swiftshader_indirect -memory 3072 -no-snapshot -no-metrics >/tmp/out/emu.log 2>&1 &
timeout 200 adb wait-for-device || { cat /tmp/out/avd.log /tmp/out/emu.log; tail -20 /tmp/out/server.log; exit 1; }; for _ in $(seq 100); do [ "$(adb shell getprop sys.boot_completed | tr -d '\r')" = 1 ] && break; sleep 3; done
adb root; sleep 5; adb wait-for-device
H=$(openssl x509 -subject_hash_old -noout -in /tmp/tls/ca.pem); cp /tmp/tls/ca.pem /tmp/tls/$H.0; adb push /tmp/tls/$H.0 /data/local/tmp/
adb shell "mkdir -p /data/local/tmp/c && cp /system/etc/security/cacerts/* /data/local/tmp/c/ && mount -t tmpfs tmpfs /system/etc/security/cacerts && cp /data/local/tmp/c/* /data/local/tmp/$H.0 /system/etc/security/cacerts/ && chmod 644 /system/etc/security/cacerts/* && chcon u:object_r:system_file:s0 /system/etc/security/cacerts/*"
for s in window_animation_scale transition_animation_scale animator_duration_scale; do adb shell settings put global $s 0; done
BT=$(ls -d "$ANDROID_HOME"/build-tools/* | tail -1)
keytool -genkeypair -keystore /tmp/k.jks -storepass smokepass -alias a -keyalg RSA -dname CN=smoke
"$BT/zipalign" -f -P 16 4 /tmp/apk/app-release-unsigned.apk /tmp/app.apk && "$BT/apksigner" sign --ks /tmp/k.jks --ks-pass pass:smokepass /tmp/app.apk
adb install -r /tmp/app.apk
adb logcat -c
timeout 1200 bash .github/smoke/steps.sh
echo "=== crash buffer"; adb logcat -d -b crash | tail -80
adb logcat -d > /tmp/out/logcat.txt
echo "=== server"; grep '"status": [45]' /tmp/out/server.log | cut -c1-200 | tail -30
