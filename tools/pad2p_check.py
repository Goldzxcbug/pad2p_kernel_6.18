#!/usr/bin/env python3
"""Read-only OPD2413 checks. Run with no flags for a snapshot.
Use --duration 1800 --interval 5 for active workloads, preferably on wireless ADB.
Do not poll during standby. Collect separate snapshots before and after sleep.
Compare repeated runs with --compare out/checks/*-game*/report.json.
"""
import argparse
import collections
import datetime
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
FULL = ROOT / "out/boot/full"

# Android's /proc/uptime includes suspended time, /proc/timer_list uses monotonic time.
SAMPLE = r"""
[ "$(id -u)" = 0 ] || exit 2
readval() {
    if [ -r "$2" ]; then
        printf '%s=%s\n' "$1" "$(cat "$2")"
    fi
}
readval boot /proc/sys/kernel/random/boot_id
echo elapsed=$(cut -d' ' -f1 /proc/uptime)
echo awake_ns=$(head -3 /proc/timer_list 2>/dev/null | awk '/now at/{print $3}')
for k in temp capacity charge_counter status voltage_now; do
    readval "$k" /sys/class/power_supply/battery/"$k"
done
readval usb_online /sys/class/power_supply/usb/online
readval auto_attach /proc/sys/hmbird_II/auto_attach
for k in mode active enqueue_us wakeups interactive_hits rt_hits enqueue_hints compute_hits \
         preempt_guard preempt_skips preempt_hints mem_guard mem_hits pressure pressure_windows \
         pressure_enqueues pressure_prime pressure_votes; do
    readval "ds_sched_$k" "/proc/sys/kernel/ds_sched_$k"
done
for k in state enable_seq nr_rejected; do readval "$k" /sys/kernel/sched_ext/"$k"; done
if [ -r /sys/kernel/sched_ext/root/ops ]; then
    echo "scx_ops=$(cat /sys/kernel/sched_ext/root/ops 2>/dev/null)"
fi
for k in 0 6; do readval governor$k /sys/devices/system/cpu/cpufreq/policy$k/scaling_governor; done
for k in success fail; do readval "$k" /sys/power/suspend_stats/"$k"; done
awk '{print "psi_"$1"_"$5}' /proc/pressure/memory
awk '/^(pswpin|pswpout|pgscan_kswapd|pgscan_direct) /{print "host_"$1"="$2}' /proc/vmstat
"""

MEMORY = r"""
v2=/sys/fs/cgroup/droidspaces/__CONTAINER__
v1=/dev/memcg/droidspaces/__CONTAINER__
if [ -r "$v2/memory.current" ]; then
    echo memcg_version=v2
    echo memcg_inode=$(stat -c %i "$v2")
    readval memcg_current "$v2/memory.current"
    readval memcg_max "$v2/memory.max"
    readval memcg_low "$v2/memory.low"
    readval memcg_total_swap "$v2/memory.swap.current"
    if [ -r "$v2/memory.events" ]; then
        awk '$1=="max"{print "memcg_failcnt="$2}
             $1=="low"||$1=="high"||$1=="oom"||$1=="oom_kill"{print "memcg_events_"$1"="$2}' \
            "$v2/memory.events"
    fi
    if [ -r "$v2/memory.stat" ]; then
        awk '$1=="anon"{print "memcg_total_rss="$2}
             $1=="pgmajfault"||$1=="workingset_refault_anon"||$1=="workingset_refault_file"{
                 print "memcg_total_"$1"="$2
             }' "$v2/memory.stat"
    fi
elif [ -r "$v1/memory.stat" ]; then
    echo memcg_version=v1
    echo memcg_inode=$(stat -c %i "$v1")
    readval memcg_current "$v1/memory.usage_in_bytes"
    readval memcg_max "$v1/memory.limit_in_bytes"
    readval memcg_low "$v1/memory.soft_limit_in_bytes"
    readval memcg_failcnt "$v1/memory.failcnt"
    awk '/^(total_workingset_refault_anon|total_workingset_refault_file|total_pgmajfault|total_swap|total_rss) / {
        print "memcg_"$1"="$2
    }' "$v1/memory.stat"
else
    echo 'No matching v2 or v1 memory group (check /sys/fs/cgroup/droidspaces/cgroup.subtree_control for +memory)' >&2
    exit 1
fi
"""

HEALTH = r"""
echo model=$(getprop ro.product.model)
echo rom=$(getprop ro.build.display.id)
echo release=$(uname -r)
echo reason=$(getprop sys.boot.reason)
echo boot_completed=$(getprop sys.boot_completed)
echo bpf_loaded=$(getprop bpf.progs_loaded)
echo netd=$(getprop init.svc.netd)
echo netd_pid=$(pidof netd)
echo zygote=$(getprop init.svc.zygote)
echo system_server_pid=$(pidof system_server)
echo netd_map_errors=$(logcat -d -b main -s NetdUpdatable:E 2>/dev/null | grep -Ec 'map (create|write) failed')
echo selinux=$(getenforce)
echo modules=$(wc -l < /proc/modules)
echo manager_pid=$(pidof oplusHmbirdBpfManager)
echo amplifiers=$(ls /proc/audio_pa_i2c_aging | grep -c '^pa_')
echo swaps=$(awk 'NR>1{print $1}' /proc/swaps)
echo dev_memcg_mounted=$(grep -c ' /dev/memcg cgroup ' /proc/mounts || true)
readval cgroup2_subtree_root /sys/fs/cgroup/cgroup.subtree_control
readval cgroup2_subtree_apps /sys/fs/cgroup/apps/cgroup.subtree_control
readval cgroup2_subtree_droidspaces /sys/fs/cgroup/droidspaces/cgroup.subtree_control
if [ -r /sys/kernel/op13_memcg_v2/status ]; then
    sed 's/^/op13_memcg_v2./' /sys/kernel/op13_memcg_v2/status
fi
echo pstore_mounted=$(grep -c ' /sys/fs/pstore pstore ' /proc/mounts)
echo pstore_files=$(ls /sys/fs/pstore)
uart=/proc/device-tree/soc/qcom,qupv3_1_geni_se@ac0000/qcom,qup_uart@a9c000
if [ -r "$uart/status" ]; then
    echo debug_uart_status=$(tr -d '\000' < "$uart/status")
fi
for f in /sys/bus/platform/drivers/qnoc-sun/*interconnect*/state_synced; do
    node=${f%/*}
    readval "icc_synced.${node##*/}" "$f"
done
debugfs=$(awk '$3=="debugfs" {print $2; exit}' /proc/mounts)
icc="$debugfs/interconnect/interconnect_summary"
if [ -n "$debugfs" ] && [ -r "$icc" ]; then
    awk '$1=="ebi" {print "ebi_peak_kBps=" $3; exit}' "$icc"
fi
readval unprivileged_bpf_disabled /proc/sys/kernel/unprivileged_bpf_disabled
readval spectre_v2 /sys/devices/system/cpu/vulnerabilities/spectre_v2
for console in /sys/fs/pstore/console-ramoops-*; do
    [ -r "$console" ] || continue
    echo "${console##*/}.bytes=$(wc -c < "$console")"
    echo "${console##*/}.warning_lines=$(grep -acE 'WARNING: CPU:|Kernel panic|Oops:|(^|[[:space:]])BUG:' "$console" || true)"
    echo "${console##*/}.trace_lines=$(grep -ac 'Call trace:' "$console" || true)"
done
readval backend /sys/module/pstore/parameters/backend
for k in record_size console_size pmsg_size; do readval "$k" /sys/module/ramoops/parameters/"$k"; done
readval taint /proc/sys/kernel/tainted
readval wlan0 /sys/class/net/wlan0/operstate
readval usb_type /sys/class/power_supply/usb/usb_type
for f in /sys/power/suspend_stats/*; do readval "${f##*/}" "$f"; done
for f in /sys/kernel/notes /sys/module/*/notes/.note.gnu.build-id; do
    case "$f" in
        /sys/kernel/notes) name=kernel ;;
        *) name=${f#/sys/module/}; name=${name%%/*}
           case "$name" in __MODULES__) ;; *) continue ;; esac ;;
    esac
    echo id.$name=$(od -An -v -tx1 "$f" | tr -d ' \n')
done
# These services may not exist yet if netd is aborting during early boot.
if [ "$(getprop sys.boot_completed)" = 1 ]; then
    dumpsys batterystats | grep -E 'Time on battery( screen off)?:|Total run time:' | head -3
    dumpsys wifi | grep -E 'numSetupSoftApInterfaceFailureDueTo|^ *mWifiApState='
fi
echo ---dmesg---
dmesg
"""

ISSUE = re.compile(r'WARNING:|\bBUG:|\bOops:|Kernel panic|Unable to handle kernel|'
                   r'Call trace:|soft lockup|hard LOCKUP|blocked for more than|'
                   r'rcu.*detected stalls|hb_bpf_cpuperf_set|cfg_cpus|wiphy_lock|'
                   r'sched_ext: (ops error detected without ops|.*runnable task stall|.*failed to run for)|'
                   r'hmbird_op16: .*(fallback, blocked|failed|incomplete governor rollback|ACK without active)|'
                   r'cnss_pci_suspend.*(error|fail)|watchdog bite', re.I)
PM = re.compile(r'failed to suspend:|not prepared for power transition|Abort: |'
                r'PM: Some devices failed|PM: dpm_run_callback')


def read_values(data):
    return dict(line.split("=", 1) for line in data.splitlines() if "=" in line)


def health(data, ids, events_path):
    info, sep, log = data.partition("---dmesg---\n")
    if not sep or not log.strip():
        raise ValueError("Kernel log unavailable")
    values = read_values(info)
    values["netd_probe_seen"] = "bpf: allowing Android netd array self-test (mode 2)" in log
    checks = {}
    for module, expected in ids.items():
        # Little-endian ELF NT_GNU_BUILD_ID with a 20-byte descriptor.
        match = re.search(r"040000001400000003000000474e5500([0-9a-f]{40})",
                          values.pop("id." + module, ""))
        actual = match[1] if match else None
        checks[module] = dict(actual=actual, expected=expected,
                              status="missing" if not actual else "match" if actual == expected else "mismatch")
    lines = log.splitlines()
    issues = [s for s in lines if ISSUE.search(s)]
    events = [s for s in lines if PM.search(s)]
    events_path.write_text("".join(s + "\n" for s in lines if ISSUE.search(s) or PM.search(s)))
    times = re.findall(r"^\[\s*(\d+\.\d+)\]", log, re.M)
    return dict(device=values, builds=checks, battery_stats=[s.strip() for s in info.splitlines()
                if "Time on battery" in s or "Total run time:" in s],
                log_window_monotonic_s=[times[0], times[-1]] if times else [],
                alerts=len(issues), pm_lines=len(events))


def expected_ids():
    ids = {"kernel": (FULL / "build-id.txt").read_text().strip()}
    for line in (FULL / "module-build-ids.tsv").read_text().splitlines():
        ident, path = line.split()
        name = Path(path).stem.replace("-", "_")
        if not re.fullmatch(r"\w+", name):
            raise ValueError(f"Invalid module name {name}")
        ids[name] = ident
    return ids


def summarize(rows):
    first, last = rows[0], rows[-1]
    if not first.get("boot") or any(r.get("boot") != first["boot"] for r in rows):
        raise ValueError("Missing or changed boot ID")
    seconds = float(last["elapsed"]) - float(first["elapsed"])
    if seconds <= 0:
        raise ValueError("No elapsed time")
    result = dict(seconds=round(seconds, 2), samples=len(rows))
    for k in ("state", "auto_attach", "governor0", "governor6", "status", "usb_online",
              "ds_sched_mode", "ds_sched_active", "ds_sched_enqueue_us", "ds_sched_pressure",
              "ds_sched_preempt_guard", "ds_sched_mem_guard"):
        result[k] = dict(collections.Counter(r.get(k, "unknown") for r in rows))
    if any("memcg_version" in r for r in rows):
        result["memcg_version"] = dict(collections.Counter(r.get("memcg_version", "unknown") for r in rows))
    if any("memcg_inode" in r for r in rows):
        if not first.get("memcg_inode") or any(r.get("memcg_inode") != first["memcg_inode"] for r in rows):
            raise ValueError("Memory group disappeared or changed during sampling")
        for k in ("memcg_total_swap", "memcg_total_rss", "memcg_current"):
            if all(r.get(k) for r in rows):
                values = [int(r[k]) for r in rows]
                result[k + "_bytes"] = dict(start=values[0], end=values[-1], peak=max(values))
    for k in ("success", "fail", "enable_seq", "nr_rejected", "psi_some_total", "psi_full_total",
              "ds_sched_wakeups", "ds_sched_interactive_hits", "ds_sched_compute_hits",
              "ds_sched_rt_hits", "ds_sched_enqueue_hints", "ds_sched_pressure_windows",
              "ds_sched_pressure_enqueues", "ds_sched_pressure_prime", "ds_sched_pressure_votes",
              "ds_sched_preempt_skips", "ds_sched_preempt_hints", "ds_sched_mem_hits",
              "host_pswpin", "host_pswpout", "host_pgscan_kswapd", "host_pgscan_direct",
              "memcg_failcnt", "memcg_events_low", "memcg_events_high", "memcg_events_oom",
              "memcg_events_oom_kill", "memcg_total_pgmajfault",
              "memcg_total_workingset_refault_anon", "memcg_total_workingset_refault_file"):
        if first.get(k) and last.get(k):
            result[k + "_delta"] = int(last[k]) - int(first[k])
    if first.get("awake_ns") and last.get("awake_ns"):
        awake = (int(last["awake_ns"]) - int(first["awake_ns"])) / 1e9
        result["estimated_suspend_s"] = round(max(0, seconds - awake), 2)
    temps = [int(r["temp"]) / 10 for r in rows if r.get("temp")]
    if temps:
        result["battery_C"] = dict(start=temps[0], end=temps[-1], peak=max(temps))
    if all(r.get("status") == "Discharging" and r.get("usb_online") == "0" and
           r.get("charge_counter") for r in rows):
        mah = (int(first["charge_counter"]) - int(last["charge_counter"])) / 1000
        if mah > 0:
            result.update(discharge_mAh=mah, average_mA=round(mah * 3600 / seconds, 1))
    return result


def compare(paths):
    """Only aggregate the same scene, build, scheduler and power source."""
    groups = collections.defaultdict(list)
    for path in paths:
        report = json.loads(path.read_text())
        work = report["workload"]
        kernel = report["builds"]["kernel"]["actual"]
        if not kernel:
            raise ValueError(f"Unknown kernel in {path}")
        key = (report["label"], kernel, report["duration"], report.get("container"),
               tuple(sorted(work.get("memcg_version", {"unknown": 0}))),
               tuple(sorted(work.get("ds_sched_mem_guard", {"unknown": 0}))),
               tuple(sorted(work.get("ds_sched_mode", {"unknown": 0}))),
               tuple(sorted(work.get("ds_sched_preempt_guard", {"unknown": 0}))),
               tuple(sorted(work.get("ds_sched_pressure", {"unknown": 0}))),
               tuple(sorted(work.get("ds_sched_enqueue_us", {"unknown": 0}))), *(tuple(sorted(work[k]))
               for k in ("auto_attach", "state", "governor0", "governor6", "status", "usb_online")))
        groups[key].append(work)
    for key, runs in groups.items():
        print(*key, f"runs={len(runs)}")
        for metric in ("average_mA", "discharge_mAh", "peak_battery_C", "psi_full_total_delta",
                       "nr_rejected_delta", "fail_delta", "ds_sched_wakeups_delta",
                       "ds_sched_interactive_hits_delta", "ds_sched_compute_hits_delta",
                       "ds_sched_rt_hits_delta", "ds_sched_enqueue_hints_delta",
                       "ds_sched_pressure_windows_delta", "ds_sched_pressure_enqueues_delta",
                       "ds_sched_pressure_prime_delta", "ds_sched_pressure_votes_delta",
                       "ds_sched_preempt_skips_delta", "ds_sched_preempt_hints_delta",
                       "ds_sched_mem_hits_delta", "memcg_total_pgmajfault_delta",
                       "memcg_total_workingset_refault_anon_delta", "memcg_total_workingset_refault_file_delta",
                       "memcg_failcnt_delta", "memcg_events_high_delta",
                       "memcg_events_oom_delta", "memcg_events_oom_kill_delta",
                       "host_pswpin_delta", "host_pswpout_delta",
                       "host_pgscan_kswapd_delta", "host_pgscan_direct_delta"):
            values = [v for r in runs if (v := (r.get("battery_C", {}).get("peak")
                      if metric == "peak_battery_C" else r.get(metric))) is not None]
            if values:
                print(f"  {metric} median={statistics.median(values):g} "
                      f"range={min(values):g}..{max(values):g} n={len(values)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--serial")
    ap.add_argument("--container", help="Droidspaces memory group name (CGv2 or CGv1), e.g. Ubuntu26")
    ap.add_argument("--duration", type=int, default=0, help="active workload seconds")
    ap.add_argument("--interval", type=int, default=5)
    ap.add_argument("--label", default="check")
    ap.add_argument("--compare", type=Path, nargs="+", metavar="REPORT")
    args = ap.parse_args()
    if args.compare:
        return compare(args.compare)
    if args.duration < 0 or args.interval < 1 or not re.fullmatch(r"[\w-]+", args.label):
        ap.error("Need nonnegative duration, positive interval and a simple label")
    sample = SAMPLE
    if args.container is not None:
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", args.container):
            ap.error("Expected a single Droidspaces memory group name")
        sample += MEMORY.replace("__CONTAINER__", args.container)
    adb = ["adb"] + (["-s", args.serial] if args.serial else [])

    def shell(script):
        proc = subprocess.run(adb + ["shell", "su", "-c", "sh"], input=script, text=True,
                              errors="replace", capture_output=True, timeout=45)
        if proc.returncode or proc.stderr.strip():
            raise ValueError(proc.stderr.strip() or f"adb/su failed ({proc.returncode})")
        return proc.stdout

    if subprocess.check_output(adb + ["shell", "getprop", "ro.product.model"],
                               text=True, timeout=10).strip() != "OPD2413":
        ap.error("Expected OPD2413")
    folder = ROOT / "out/checks" / (datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + args.label)
    folder.mkdir(mode=0o700, parents=True)
    print(folder, flush=True)
    ids = expected_ids()
    probe = sample + HEALTH.replace("__MODULES__", "|".join(ids))
    report = health(shell(probe), ids, folder / "events.log")
    report.update(label=args.label, duration=args.duration, container=args.container)
    output = folder / "report.json"
    output.write_text(json.dumps(report, indent=2) + "\n")
    if args.duration:
        rows = []
        start = time.monotonic()
        with (folder / "samples.jsonl").open("w") as stream:
            for offset in [*range(0, args.duration, args.interval), args.duration]:
                time.sleep(max(0, start + offset - time.monotonic()))
                row = read_values(shell(sample))
                if row.get("boot") != report["device"].get("boot"):
                    raise ValueError("Device restarted")
                print(json.dumps(row), file=stream, flush=True)
                rows.append(row)
        report["workload"] = summarize(rows)
        after = health(shell(probe), ids, folder / "events-end.log")
        if after["device"]["boot"] != rows[-1]["boot"]:
            raise ValueError("Device restarted after sampling")
        report["after"] = after
    text = json.dumps(report, indent=2, ensure_ascii=False)
    output.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
