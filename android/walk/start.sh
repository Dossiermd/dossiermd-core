#!/usr/bin/env bash
# Start a DossierMD server and an Android emulator, and install the release app given as $1 on it.
# For a throwaway machine with KVM, PostgreSQL on :5432 and Redis on :6379 (android-walk.yml).
set -euo pipefail
cd "$(dirname "$0")/../.."
apk=$1
out=/tmp/walk
mkdir -p "$out" /tmp/tls
export ANDROID_AVD_HOME=/tmp/avd
mkdir -p "$ANDROID_AVD_HOME"
export PATH="$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"
tools=$(find "$ANDROID_HOME/cmdline-tools" -maxdepth 2 -name bin | sort | tail -n1)
image="system-images;android-30;google_apis;x86_64"
(
  yes | "$tools/sdkmanager" "$image" emulator > "$out/sdk.log" 2>&1 || true
  echo no | "$tools/avdmanager" create avd -p "$ANDROID_AVD_HOME/walk.avd" -n walk -k "$image" -d pixel_4 > "$out/avd.log" 2>&1
) &
image_ready=$!

# The release app talks to https only, so the server gets a certificate from a throwaway CA.
(
  cd /tmp/tls
  openssl req -x509 -newkey rsa:2048 -nodes -days 3 -keyout ca.key -out ca.pem -subj "/CN=Walk CA"
  openssl req -newkey rsa:2048 -nodes -keyout server.key -out server.csr -subj "/CN=10.0.2.2"
  printf 'subjectAltName=IP:10.0.2.2\nbasicConstraints=CA:FALSE\n' > ext
  openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 3 -extfile ext -out server.pem
) 2> /dev/null
set -a
# shellcheck source=android/walk/server.env
. android/walk/server.env
set +a
python -m app.cli migrate
python -m app.cli reapply-erasures
# Every feature on, those a server starts without too: a page nobody sees here is a page nobody tests.
python - << 'PYTHON'
import asyncio

from sqlalchemy import update

from app.db import SessionLocal
from app.models.feature_flag import FeatureFlag
from app.services.feature_flags import ensure_known_flags


async def main() -> None:
    async with SessionLocal() as session:
        await ensure_known_flags(session)
        await session.flush()
        await session.execute(update(FeatureFlag).values(default_enabled=True))
        await session.commit()


asyncio.run(main())
PYTHON
PYTHONPATH=android/walk:. nohup uvicorn server:app --host 0.0.0.0 --port 7443 --no-access-log \
  --ssl-keyfile /tmp/tls/server.key --ssl-certfile /tmp/tls/server.pem > "$out/server.log" 2>&1 < /dev/null &

wait "$image_ready"
nohup emulator -avd walk -no-window -no-audio -no-boot-anim -gpu swiftshader_indirect -memory 3072 \
  -no-snapshot -no-metrics > "$out/emulator.log" 2>&1 < /dev/null &
timeout 300 adb wait-for-device
timeout 300 adb shell 'while [ "$(getprop sys.boot_completed)" != 1 ]; do sleep 1; done'
# The connection can drop just after the start and while adbd restarts as root: ask until it is root.
for _ in $(seq 20); do
  adb root || true
  sleep 3
  timeout 60 adb wait-for-device
  if [ "$(adb shell id -u | tr -d '\r')" = 0 ]; then break; fi
done

# Trust the throwaway CA the way a phone trusts a real one: as a system certificate.
name=$(openssl x509 -subject_hash_old -noout -in /tmp/tls/ca.pem).0
adb push /tmp/tls/ca.pem "/data/local/tmp/$name"
adb shell "set -e; store=/system/etc/security/cacerts; mkdir -p /data/local/tmp/ca
  cp \$store/* /data/local/tmp/ca/; mount -t tmpfs tmpfs \$store
  cp /data/local/tmp/ca/* /data/local/tmp/$name \$store/; chmod 644 \$store/*
  chcon u:object_r:system_file:s0 \$store/*"
# No animations, and no on-screen keyboard over the forms: text arrives as from a hardware keyboard.
for scale in window_animation_scale transition_animation_scale animator_duration_scale; do
  adb shell settings put global "$scale" 0
done
for package in $(adb shell ime list -s | tr -d '\r' | cut -d/ -f1 | sort -u); do adb shell pm disable-user --user 0 "$package"; done

build_tools=$(find "$ANDROID_HOME/build-tools" -mindepth 1 -maxdepth 1 | sort -V | tail -n1)
keytool -genkeypair -keystore /tmp/walk.jks -storepass throwaway -alias walk -keyalg RSA -dname CN=walk 2> /dev/null
"$build_tools/zipalign" -f -P 16 4 "$apk" /tmp/walk.apk
"$build_tools/apksigner" sign --ks /tmp/walk.jks --ks-pass pass:throwaway /tmp/walk.apk
adb install /tmp/walk.apk
