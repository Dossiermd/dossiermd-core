"""Read-only privileged sampler; never imports the app or reads secret contents.

The measured operator remains unprivileged and non-dumpable. Only this separate
observer needs ptrace access to fd positions and the remapped job's tmpfs mount.
"""

import errno
import json
import os
import sys
import time
from pathlib import Path


def main():
    pid = int(sys.argv[1])
    spool, telemetry_path = Path(sys.argv[2]), Path(sys.argv[3])
    peaks = {
        "parent_peak_rss_bytes": 0,
        "parent_cpu_seconds": 0,
        "runner_tree_peak_rss_bytes": 0,
        "child_tmp_peak_bytes": 0,
        "spool_reserved_peak_bytes": 0,
        "spool_allocated_peak_bytes": 0,
        "spool_written_peak_bytes": 0,
        "memory_peak": 0,
        "cpu_usage_usec": 0,
        "cgroup_seen": False,
    }

    def process_sample(target):
        status = dict(
            line.split(":", 1) for line in Path(f"/proc/{target}/status").read_text().splitlines()
        )
        rss = int(status.get("VmRSS", "0 kB").split()[0]) * 1024
        raw = Path(f"/proc/{target}/stat").read_text().rsplit(")", 1)[1].split()
        return rss, (int(raw[11]) + int(raw[12])) / os.sysconf("SC_CLK_TCK")

    def peak(key, value):
        peaks[key] = max(peaks[key], value)

    telemetry = {}
    try:
        while Path(f"/proc/{pid}").exists():
            try:
                rss, cpu = process_sample(pid)
                peak("parent_peak_rss_bytes", rss)
                peak("parent_cpu_seconds", cpu)
                telemetry = json.loads(telemetry_path.read_text())
            except (FileNotFoundError, ProcessLookupError, json.JSONDecodeError):
                pass
            if "cgroup_path" in telemetry:
                group = Path(telemetry["cgroup_path"]).resolve()
                if not group.is_relative_to("/sys/fs/cgroup") or group == Path("/sys/fs/cgroup"):
                    raise ValueError("invalid observed cgroup")
                try:
                    peak("memory_peak", int((group / "memory.peak").read_text()))
                    peak(
                        "cpu_usage_usec",
                        int(
                            dict(
                                line.split()
                                for line in (group / "cpu.stat").read_text().splitlines()
                            )["usage_usec"]
                        ),
                    )
                    pids = [int(value) for value in (group / "cgroup.procs").read_text().split()]
                    peaks["cgroup_seen"] = True
                    tree_rss = 0
                    for child in pids:
                        try:
                            tree_rss += process_sample(child)[0]
                            stats = os.statvfs(f"/proc/{child}/root/tmp")
                            peak(
                                "child_tmp_peak_bytes",
                                (stats.f_blocks - stats.f_bfree) * stats.f_frsize,
                            )
                        except (FileNotFoundError, ProcessLookupError):
                            pass
                    peak("runner_tree_peak_rss_bytes", tree_rss)
                except OSError as exc:
                    # A cgroup being torn down answers ENOENT or ENODEV (as in
                    # parser_runner/runtime.py _measure); an ENODEV here crashed the observer.
                    if exc.errno not in (errno.ENOENT, errno.ENODEV):
                        raise
            try:
                descriptors = list(Path(f"/proc/{pid}/fd").iterdir())
                for path in spool.glob("restore-*"):
                    info = path.stat()
                    peak("spool_reserved_peak_bytes", info.st_size)
                    peak("spool_allocated_peak_bytes", info.st_blocks * 512)
                    for fd in descriptors:
                        try:
                            if fd.resolve() == path:
                                fields = dict(
                                    line.split(":", 1)
                                    for line in Path(f"/proc/{pid}/fdinfo/{fd.name}")
                                    .read_text()
                                    .splitlines()
                                )
                                peak("spool_written_peak_bytes", int(fields["pos"]))
                        except FileNotFoundError:
                            pass
            except (FileNotFoundError, ProcessLookupError):
                pass
            time.sleep(0.01)
    except PermissionError:
        print(json.dumps({"observer_error": "privileged runtime observation required"}))
        return 1
    print(json.dumps(peaks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
