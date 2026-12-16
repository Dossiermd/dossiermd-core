#!/bin/sh
# Hang evidence for the Android unit-test step (android.yml). On 2026-11-13 a Robolectric test JVM
# parked forever in Espresso.onIdle (DecimalInsuranceFormsTest) and the job sat "in progress" for
# four hours with the machine idle and nothing in the log to say where. A running Robolectric
# fork burns CPU continuously; a deadlocked one uses almost none. So every WINDOW seconds this
# compares each Gradle test JVM's CPU time, and a JVM that used under MIN_CPU_S of CPU in a window
# gets one thread dump (with the JDK the JVM itself runs on). It never kills anything: the step's
# timeout-minutes ends the run, and the dumps ride the failure-report upload. An idle fork at the
# end of a run may be dumped too — harmless noise, the dump names what each thread was doing.
# The job reads no secrets, so a thread dump of its test JVMs carries none.
out="${1:?output file}"; WINDOW="${WINDOW:-600}"; MIN_CPU_S="${MIN_CPU_S:-5}"
tck=$(getconf CLK_TCK); state=$(mktemp -d)
cpu_ticks() { sed 's/.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $12 + $13}'; }
while :; do
  sleep "$WINDOW"
  for p in $(pgrep -f 'Gradle Test Executor'); do
    now=$(cpu_ticks "$p") || continue; [ -n "$now" ] || continue
    if [ -f "$state/$p" ] && [ ! -f "$state/$p.dumped" ]; then
      used=$(( (now - $(cat "$state/$p")) / tck ))
      if [ "$used" -lt "$MIN_CPU_S" ]; then
        jcmd="$(dirname "$(readlink "/proc/$p/exe")")/jcmd"
        { echo "=== $(date -u +%T) test JVM $p used ${used}s CPU in ${WINDOW}s: possible hang ==="
          timeout 60 "$jcmd" "$p" Thread.print 2>&1 || echo "jcmd failed"; } >> "$out"
        touch "$state/$p.dumped"
      fi
    fi
    echo "$now" > "$state/$p"
  done
done
