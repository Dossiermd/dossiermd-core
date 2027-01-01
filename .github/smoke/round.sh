#!/usr/bin/env bash
# TEMPORARY: waits for a new steps.sh on the branch, runs it, leaves the output in /tmp/r.
N=$1; F=$2; export PATH="$ANDROID_HOME/platform-tools:$PATH"; cd "$GITHUB_WORKSPACE"; rm -rf /tmp/r; mkdir -p /tmp/r
for _ in $(seq 300); do
  gh api "repos/$GITHUB_REPOSITORY/contents/.github/smoke/$F?ref=$GITHUB_REF_NAME" -H 'Accept: application/vnd.github.raw' > /tmp/new.sh
  grep -q "^# round $N\$" /tmp/new.sh && break
  grep -q '^# stop$' /tmp/new.sh && exit 0
  sleep 8
done
cp /tmp/new.sh /tmp/steps.sh; adb logcat -c
timeout 600 bash /tmp/steps.sh > /tmp/r/out.txt 2>&1
echo "=== crash buffer" >> /tmp/r/out.txt; adb logcat -d -b crash | tail -80 >> /tmp/r/out.txt
adb logcat -d > /tmp/r/logcat.txt; adb exec-out screencap -p > /tmp/r/end.png
[ -f /tmp/out/server.log ] && grep '"status": [45]' /tmp/out/server.log | cut -c1-240 | tail -30 >> /tmp/r/out.txt; tail -200 /tmp/out/server.log > /tmp/r/server.txt
exit 0
