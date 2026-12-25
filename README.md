# OnePlus Pad 2 Pro · Linux 6.18

This OPD2413 (erhai, SM8750) port uses Android Common Kernel **6.18.68** and the [test-97 source changes](https://github.com/palazik/op13_kernel_6.18/commit/0866296accea2ccad3e0bd71e4a934b30d217932) from palazik. The test number refers to the upstream OnePlus 13 release. This tablet build still needs on-device testing.

## Tablet support

- Pogo keyboard and touchpad, SuperVOOC, USB RNDIS tethering and the OPD2413 reboot fixes.
- Droidspaces and Anland support, including namespaces, Rust Binder, NTSYNC, IPv6 NAT and tmpfs extended attributes.
- The SM8750 Wi-Fi stack uses `qca_cld3_peach_v2`. The build excludes the SM8850 qcacld fallback.
- The low-memory and process statistics paths in `mm_osvelte` skip Rust ashmem objects.
- WALT and the HMBird II kernel driver build together. ColorOS supplies the proprietary BPF programs. On OPD2413 16.0.7.200 the manager loads `libhmbird_v1.so` and `libhmbird_v2.so`. This repository does not distribute them.
- The kernel includes NoMount and fgetpriority. KernelSU remains optional. The build supplies separate KowSU, official KernelSU and BakaSU modules. Use only one LKM from the matching build.

## HMBird II game scheduling

The default `/proc/sys/hmbird_II/auto_attach` mode is 1 (zero-module automatic HMBird II for any `/proc/game_opt/game_pid` game, while seamlessly yielding if ColorOS's official `gameopt-service` has already attached `hmbird_II` natively). The driver starts `oplusHmbirdBpfManager` early at boot (5 s, retrying every 2 s) so it is ready before `gameopt-service` checks for it. When mode 1 owns a session, it applies official SM8750 `hmbird` governor tunables (`mul_tl=0`, `target_loads=80/76`, `apply_freq_immediately=1`), bridges `COSA`/`gameopt-service` `/proc/oplus_scheduler/sched_assist/pipeline_pids_cpus` entries into HMBird II `prefer_cpu` hints (temporarily relaxing conflicting `bind_list` masks such as stock `0-5` on a CPU 7 pipeline thread and restoring them on exit), and retries transient socket connect errors. Mode 0 leaves control strictly to official `gameopt-service` cloud config, and mode 2 requests a forced session. Only root can change the mode.

After a watchdog exit, an unconfirmed attach or a failed governor switch, mode 1/2 blocks further attempts for that game PID and switches policies still using HMBird back to WALT on teardown. Two consecutive checks showing an external governor change also end an automatic session. Restart the game with a new PID to try again, or set mode 0 and then 1 to rearm it explicitly.

While `hmbird_II` is active (official or automatic), the kernel relaxes the plugin's CPU veto after 100 ms of runnable wait, validates `scx_entity_pool` ownership by `task_struct *` (preventing `dup_task_struct` from wiping the parent's `sched_prop` before `alloc_pid()` and blocking PID-reuse stale leaks), strips disjoint `prefer_cpu` hints in `hb_bpf_task_sched_prop()` so `hmbird_II_select_cpu()` cannot wipe `allowed_mask` and return `NR_CPUS` (32), populates `hb_bpf_get_topapp_boost_tbl()` (toggleable via `/proc/sys/hmbird_II/topapp_boost`), exposes `/proc/sys/hmbird_II/perf_mode_req`, and temporarily widens multi-CPU user tasks pinned exclusively to reserved/exclusive CPUs (such as `gameopt-service`'s `ControlLooper` on CPUs 6–7 under `cpus_reserved=0xf0`) before restoring them asynchronously via `set_cpus_allowed_ptr()` after `SCX_DISABLED`. The kernel caps the `hmbird_II` watchdog timeout at two seconds and normally checks every half-timeout. Detection can take longer than the threshold. Other schedulers retain their own timeouts.

After building, run `python3 tools/test_hmbird_auto.py` and `python3 tools/test_hmbird_detach.py`. On the tablet, use `python3 tools/pad2p_check.py --duration 90 --interval 1 --label game`. Verify `state=enabled`, `scx_ops=hmbird_II` and both governors during gameplay. A governor name alone cannot confirm that the BPF scheduler is active.

## Erhai DDR frequency scaling

The boot image blacklists `qcom_geni_serial_init` so the vendor serial driver owns the high-speed ports. On Erhai the stock device tree still enables the unused debug UART at `0xa9c000`. Five interconnect providers then wait for that UART to bind, keeping the initial maximum DDR bandwidth request alive.

With the blacklist in effect, the kernel marks just that debug UART disabled in the in-memory device tree before platform devices are created. The stock device tree on disk, high-speed serial ports, frequency limits and system-wide supplier checks stay unchanged.

Run `python3 tools/test_erhai_uart.py` after preparing the kernel tree. After boot, `python3 tools/pad2p_check.py` should report `debug_uart_status=disabled` and all 14 `icc_synced.*` values at 1. When debugfs is available, check that `ebi_peak_kBps` drops below 2147483647 at idle. This measures the bandwidth request. To verify actual DDR residency, compare two firmware snapshots from the Qualcomm `DDR_STATS_IOCTL` on `/dev/stats`. The CPU's `bus_dcvs/DDR/cur_freq` alone cannot establish the hardware frequency.

`tools/pad2p_ddr.c` samples that ioctl twice over 12 seconds and reports the distribution across active frequency bins. Build with `aarch64-linux-gnu-gcc -static -O2 -o out/pad2p_ddr tools/pad2p_ddr.c` and run the binary as root on the tablet. A brief visit to the highest bin under load is normal.

## Droidspaces scheduling

The kernel uses WALT's wakeup hook. No display server, app name or companion daemon is required. Default mode matches user tasks in a child PID namespace under the cgroup v2 path `/droidspaces/<container>/...` used by Droidspaces v7. This includes `ds-enter` sessions. The host monitor, other PID sandboxes and unrelated Android tasks keep their existing scheduling. Check the host view of `/proc/<host-pid>/cgroup` if a container does not register any wakeups.

- **Interactive** threads alternate short runs with sleep. The classifier looks for two short cycles with the most recent one within 100 ms, or a short cycle with at least 1 ms of runqueue wait. A qualifying run lasts 25 µs to under 4 ms with at least 500 µs of sleep. Sleep must cover at least the run time unless queueing took at least 1 ms. I/O wait, positive nice on fair tasks and batch scheduling exclude a thread from interactive boosting. This estimates latency sensitivity without identifying a focused window.
- **Realtime** threads using `SCHED_RR` or `SCHED_FIFO` must also spend at least 1/16 of the cycle executing or wait at least 1 ms in the runqueue to qualify. The RT wakeup path skips cluster packing for these interactive threads. It favors the previous CPU by up to 32 utilization units when that CPU is idle and passes WALT's candidate checks. Priority, affinity and the RT push path stay unchanged.
- **Compute** threads have high WALT demand or fair-class PELT utilization, or spend at least half a recent cycle and at least 8 ms executing. Non-background container threads (ordinary, interactive and compute) skip WALT cluster packing and use the container migration margins so active workloads can spill to Prime cores without waiting for Android's 95% threshold. Compute threads receive no interactive frequency override.
- **Ordinary** work uses the baseline `uclamp_min` floor while running (bounded by native clamps) and normal WALT balancing without packing. **Background** work includes namespace PID 1, idle-policy tasks and systemd background slices. The background limit applies to placement demand.

**Fair wakeup preemption** follows the vendor decision first. When the vendor leaves the decision open, an interactive wakeup can request an extra reschedule. By default, the kernel skips this request if the running task has higher effective priority or if the threads belong to the same process and have equal effective priority. This leaves normal fair preemption available. A parallel worker can have the same short sleep and run pattern as a renderer.

**Memory reclaim** uses active container wakeups in mode 1. An interactive thread that spent at least 1/32 of its recent 16 ms burst window executing or waited at least 1 ms for CPU time—or a sustained compute thread—can mark its memory group for 800 ms. The task's memory group must match its container under either the v1 memory hierarchy (`/dev/memcg/droidspaces/<container>`) or the unified cgroup v2 hierarchy (`/sys/fs/cgroup/droidspaces/<container>`, including delegated sub-cgroups). The kernel keeps 64 slots keyed by memory group ID. A collision discards the old hint.

During this window, global kswapd scans using MGLRU cap the group's local swappiness at `ds_sched_mem_swappiness` (default 80) after vendor tuning. The vendor setting on the test tablet was 160. Lower values stay intact. Both anonymous and file pages remain eligible. Scans below priority 6, direct reclaim, explicit group reclaim and proactive requests keep the original balance. The guard leaves system and cgroup settings unchanged. It can increase file cache misses and only affects future reclaim.

**Runqueue pressure** is experimental and disabled by default. The hint is available for ordinary-priority or higher-priority `SCHED_NORMAL` threads, including threads in the compute class. When enabled, the kernel checks each thread after at least 16 ms of wakeup history. A gap over 16 ms resets the window. A qualifying window has at least two cycles with 250 µs or more of execution and 250 µs or more of sleep per cycle, 25–75% of the window spent executing and at least 6.25% spent waiting for CPU time. Batch, positive-nice, realtime, background and I/O-wait tasks do not qualify. Queue delay includes time spent runnable after being switched out. It cannot distinguish a delayed wakeup from competition later in the same cycle.

For the next 16 ms the optional placement hint lets WALT prefer an idle CPU in the highest-capacity cluster before checking the previous CPU. The CPU must be allowed, pass WALT's exclusion checks and have spare capacity for the clamped demand. The optional frequency hint lets a qualifying enqueue request the same bounded utilization floor as an interactive wakeup. Pressure alone never enables extra preemption, predicted load or vendor soft-limit relaxation.

The most recent wakeup of each thread is sampled in a fixed 2,048-entry cache. An index collision drops old history. Thread ID, start time, cgroup ID and scheduler epoch guard against reusing another thread's hints. There is no fixed container count, task-list scan or periodic polling. Switching mode or enabling sched_ext invalidates the history. WALT resumes sampling after sched_ext detaches.

The thread's interactive hint expires after 20 ms or 8 ms of accounted CPU runtime, whichever comes first. Only a running interactive thread enables extra predicted load and vendor soft-limit relaxation. The down-rate delay stays active on the same frequency policy for up to `down_hold_us` after an interactive thread has run there so brief inter-frame idle gaps do not drop frequency immediately. Native task clamps, runqueue buckets and Android RTG membership stay intact.

At wakeup enqueue, the destination CPU may still be running another thread. An interactive wakee that meets the 1/32 rolling-window execution or 1 ms queueing threshold requests a WALT frequency update then. The destination CPU contributes a utilization floor bounded by the wakee's active maximum clamp. This floor can affect other tasks sharing the frequency policy for up to 3 ms by default, even after sleep or migration. Repeated wakeups on that CPU cannot extend the current window. The governor drops the vote on its next evaluation after expiry. Switching mode or enabling sched_ext invalidates pending votes.

The controls live under `/proc/sys/kernel/ds_sched_*`.

| Suffix | Default | Meaning |
| --- | ---: | --- |
| `mode` | 1 | 0 disables hints, 1 targets Droidspaces, 2 applies the same classifier to **all** child PID namespaces, including unrelated sandboxes |
| `preempt_guard` | 1 | 1 leaves equal-priority peers in a process and higher-priority incumbents to fair scheduling, 0 restores the v7 extra reschedule rule |
| `mem_guard` | 1 | 0 restores the original MGLRU scan balance. Available with MEMCG and LRU_GEN |
| `mem_swappiness` | 80 | Target MGLRU kswapd swappiness cap (0–200) while the container memory guard is active |
| `mem_hits` | read only | Counts local scan decisions where the guard lowered swappiness. A hit may precede a scan that reclaims zero pages |
| `pressure` | 0 | 0 disables pressure hints, 1 enables both as in v7, 2 tests placement alone, 3 tests frequency votes alone. Changes clear history and outstanding votes |
| `hold_ms` | 800 | Maximum age of wakeup history and recent activity indicator |
| `uclamp_min` / `boost_uclamp_min` | 192 / 384 | Ordinary and interactive WALT utilization floors, subject to native clamps |
| `bg_uclamp_max` | 768 | Background placement ceiling, subject to the native minimum |
| `prime_util` | 448 | Interactive utilization threshold for searching the highest-capacity cluster first |
| `upmigrate` / `downmigrate` | 65 / 45 | Non-background container migration thresholds in percent, combined with WALT margins |
| `enqueue_us` | 3000 | Duration of the destination CPU vote in microseconds, 0 disables it and 4000 is the maximum |
| `down_hold_us` | 20000 | Minimum delay for lowering frequency during interaction |
| `smart_freq_uncap` / `bouncing_bypass` | 1 / 1 | Allow interactive policies to relax the two vendor soft limits |

`active` reports recent matched wakeups or a matching task currently running. `wakeups`, `interactive_hits` and `compute_hits` count wakeup observations. `rt_hits` counts the realtime subset of interactive hits. `enqueue_hints` counts new destination CPU votes. These counters cannot tell whether the governor changed frequency or a frame met its deadline. Mode 2 no longer forces a boost.

`preempt_skips` counts extra reschedule requests withheld by the guard. `preempt_hints` counts requests made. The fair scheduler still decides which task runs next. `pressure_windows` counts qualifying windows and `pressure_enqueues` counts wakeup enqueues while the hint is live. `pressure_prime` counts the subset that landed on CPUs with capacity 1024, regardless of which path selected them. The WALT `sched_task_util` trace marks the dedicated selection path with `DS_IDLE_PRIME_FASTPATH` when it survives later vendor preferences. `pressure_votes` counts new votes attributable solely to pressure, excluding merged votes and normal interactive votes.

Keep `mode=1` and `pressure=0` to compare `preempt_guard=0` against the default of 1. Then hold the guard fixed and compare pressure modes separately. Use the same route, render distance and refresh rate. Record in-game frame times as the display can repeat frames. Separate wakeup-to-run delay from runnable time after a context switch when inspecting scheduler traces.

For a memory comparison run `python3 tools/pad2p_check.py --container Ubuntu26 --duration 90 --interval 1 --label world` with `mem_guard=0` and again with `mem_guard=1`. Use comparable starting RSS, swap usage and host memory pressure. Check `ds_sched_mem_hits_delta` on the enabled run. If it is zero the guard was never applied. Compare anonymous and file refaults, major faults, host swap traffic and memory PSI alongside frame times. The hit counter covers all containers. The optional `--container` flag selects a single container memory group—v1 `/dev/memcg/droidspaces/<container>` or v2 `/sys/fs/cgroup/droidspaces/<container>` (including delegated sub-cgroups)—for RSS, swap usage, limit failures and fault data. Host swap counters count pages, while group RSS and swap usage are in bytes.

Run `python3 tools/test_ds_sched.py` for host policy tests. On a rooted tablet, `python3 tools/pad2p_check.py --duration 90 --interval 1 --label desktop` records activity during a workload. Compare repeated runs in modes 0 and 1 with the same workload, power source and display settings. Try a terminal session, a desktop workload and a parallel build separately. The sample interval is too coarse to measure individual interactive windows.

## Boot artifacts

The [build workflow](.github/workflows/build.yml) publishes the boot image, the installer and the three LKMs together. Back up the original boot image for your exact ROM before testing. With an unlocked bootloader, `fastboot boot boot-full.img` runs the image temporarily.

- `boot-full.img` includes the drivers and uses [OPD2413 boot properties](device/op13/stock/avb-boot.txt) for a 96 MiB partition. Check the ROM's fingerprint and security patch level before flashing a full image. Mismatched patch levels can prevent boot or rollback.
- `AnyKernel3-pad2p.zip` replaces the kernel in the active slot's boot image and keeps its header and AVB properties. It checks the tablet model or device name before writing. The installer tries to save the existing stock boot in Download. It leaves `init_boot` and the separate LKMs alone.
- [stock_boot.sh](scripts/stock_boot.sh) creates a separate boot image with a specified security patch level and an AOSP test signature. Use it only when the original boot properties need repair.

## Reporting problems

Logs from the running tablet, with root:

```bash
adb shell "su -c 'logcat -b all -d -v threadtime'" > logcat.txt
adb shell "su -c 'dmesg'" > dmesg.txt
```

If the tablet hangs or never finishes booting, restart it with Power + Volume Up and boot your normal kernel, then save the 6.18 kernel's log if it survived the restart:

```bash
adb shell "su -c 'cat /sys/fs/pstore/console-ramoops*'" > log.txt
```

For boot problems the regular image can't log, the bring-up logger can be built in: run the workflow with `logger` checked (`gh workflow run build.yml -f logger=true`). It keeps the whole boot's log in RAM across a Power + Volume Up restart, dumps the stuck tasks if Android hasn't started after 60 seconds, and holds restarts and panics on the current screen so the log isn't lost. In that log, `op13:` lines show where the boot got stuck, and `k618_load:` lines show which driver was loading.

## How it works

Drivers built for a 6.6 kernel can't load on 6.18, so most of the work is rebuilding the tablet's drivers (over 700 of them) for 6.18. Every build checks each driver's imports against the module that provides them.

1. **Kernel** — Google's ACK 6.18, with the hooks and 6.6 behaviour the vendor drivers rely on ([`tools/prep_common.sh`](tools/prep_common.sh)) and its configuration ([`tools/config_gki.sh`](tools/config_gki.sh)).
2. **SoC drivers** — clocks, pin control, interconnects, power, IOMMU, storage, USB, PCIe and more, from OnePlus' SM8850 (OnePlus 15) kernel tree, which also covers the SM8750. Adapted to 6.18 following the Xiaomi 13 Pro port ([`scripts/build_soc.sh`](scripts/build_soc.sh), [`configs/op13_overrides.bzl`](configs/op13_overrides.bzl)).
3. **Qualcomm techpacks** — display, GPU, DSPs, secure world and other multimedia drivers ([`scripts/build_tp.sh`](scripts/build_tp.sh), [`scripts/tp_op13_fix.py`](scripts/tp_op13_fix.py)).
4. **OnePlus drivers** — built from OnePlus' own build definitions: the OnePlus 13's sources first, the OnePlus 15's for selected fallbacks, with the 6.18 API changes applied ([`scripts/build_vendor.sh`](scripts/build_vendor.sh), [`scripts/vendor_fix618.py`](scripts/vendor_fix618.py), [`scripts/oplus_fix.py`](scripts/oplus_fix.py)). The display driver is the OnePlus 13's own, with OnePlus' extension ([`scripts/build_display.sh`](scripts/build_display.sh)).
5. **Boot image** ([`scripts/build_bootimg.sh`](scripts/build_bootimg.sh)) — the drivers and their load lists are packed into the kernel as an extra initramfs, unpacked after the tablet's own ramdisks. They replace the 6.6 drivers without changing `vendor_boot`, `init_boot` or `vendor_dlkm`, which is why a single `fastboot boot` can run the whole kernel. A small loader (`k618_load`) loads the second-stage drivers right after the first stage.

The tablet's stock device tree (in `vendor_boot`) stays in use, so every driver has to match OnePlus' SM8750 device tree.

### Performance and memory

Both workflows are triggered manually (`workflow_dispatch`) with selectable build options (`gki_abi`, `memcg_v2`, `hmbird`, `perf`, `memcomp`, `kname`, `ksu_lkm`/`variant`, `logger`) and enable performance tuning by default. The tablet keeps kCFI and modular Rust Binder. [The performance configuration](perf/gki.conf) enables module BTF for HMBird II and disables DAMON. The [20 backports](perf/backports) cover page management, filesystem operations, pipe wakeups, networking and block I/O.

The test-97 SLUB patch extends per-CPU sheaves to eligible kmalloc and general caches for objects up to 2 KiB. The tablet keeps SLAB freelist hardening and randomization. KASAN and KFENCE remain compiled in with KASAN disabled at boot and the KFENCE sampling interval set to zero.

| Workflow options | Local environment | Build configuration |
|---|---|---|
| Default | `OP13_PERF=1 OP13_MEMCOMP=0 OP13_HMBIRD=1 OP13_MEMCG_V2=0 OP13_GKI_ABI=0` | OnePlus hybridswap, zram, HMBird II and stable memcg v1 (`CONFIG_MEMCG_V1=y`) |
| Enable `memcg_v2` | `OP13_MEMCG_V2=1` | Experimental Google GKI 6.18 memcg v2 (`CONFIG_MEMCG_V1=n`, HybridSwap v2, ColorOS 16 boot-only v2 compatibility) |
| Enable `gki_abi` | `OP13_GKI_ABI=1` | Strict Google `android17-6.18-kg6` ABI alignment (`-android17-6-Gold_bug`, full GKI hardening/preemption, `memcg v2`, Droidspaces `SYSVIPC` in `task_struct` KABI slots, ABI-safe perf opts) so official prebuilt KernelSU/KowSU `.ko` modules load directly |
| Enable `perf` and `memcomp` | `OP13_PERF=1 OP13_MEMCOMP=1 OP13_HMBIRD=1` | Experimental [memcomp](perf/memcomp) with LZ4, without zram |
| Disable `hmbird` | `OP13_HMBIRD=0` | Pure WALT kernel without `CONFIG_SCHED_CLASS_EXT`, HMBird II patches/SELinux rules or `oplus_bsp_sched_ext.ko` |
| Disable `perf` and `memcomp` | `OP13_PERF=0 OP13_MEMCOMP=0` | Untuned kernel with zram |

Set these variables with `export` before building locally. Start with a clean ACK checkout (`src/common`) when switching profiles, `OP13_HMBIRD`, `OP13_MEMCG_V2` or `OP13_GKI_ABI` because the kernel patches change source files. Match the options (including `hmbird`, `memcg_v2` and `gki_abi`) in the standalone LKM workflow to your boot image; with `OP13_GKI_ABI=1`, official prebuilt `android17-6.18-kg6` KernelSU/KowSU `.ko` modules can also be used directly without rebuilding LKM.

### Upstream port history

| Area | Problem on 6.18 | Fix |
|:--|:--|:--|
| Display | The DRM device wouldn't open: 6.12+ requires drivers to declare unsigned file offsets | Declared in the OnePlus 13 driver (test-66) |
| GPU | Through shmem, ColorOS' per-app memory limits refused large GPU buffers: black screenshots, Telegram and AOD artifacts | KGSL uses its own page pools, as the OnePlus 13 configures it (test-68) |
| Video | 6.18's videobuf2 refuses buffer queues without a lock, so every codec open failed and Android fell back to software codecs | The video driver's metadata queues get a lock (test-68) |
| Scheduler | OnePlus' scheduler modules didn't handle 6.18's delayed dequeue of sleeping tasks | Ported (test-64) |
| Memory | OnePlus' own zsmalloc copy predates the 6.17 rework | Hybridswap runs on the kernel's zsmalloc, loaded before the kernel's `zram` (test-67) |
| Memory (ColorOS 17) | OnePlus' UX memory pool (`uxmem_opt`) handed slab pages that still held a reference, and its allocation hook stopped UX threads' large allocations from falling back to vmalloc. GPU buffers failed in app render threads: graphics glitches, Vulkan errors, black screenshots | Pool pages handed out frozen; the hook leaves the allocation flags alone, as the OnePlus 15's version does (test-70) |
| Mobile data | 6.18.65 flushes the IOMMU's TLB only when an unmap reports its range; Qualcomm's SMMU driver never did, so stale translations stayed. The mobile-data ring was read through one, its channel failed to start and the kernel panicked 12 s into the boot | The SMMU driver reports each unmapped range, so every unmap is flushed again (test-75) |
| Boot image | `boot-full` was larger than the 96 MB `boot` partition: it ran with `fastboot boot` but couldn't be flashed | The driver layer is zstd-compressed (~84 MB), and GKI's own kernel command line is kept; from [JlANBA's fork](https://github.com/JlANBA/op13_kernel_6.18) (test-75) |
| Mobile data (rmnet) | The OnePlus 13's own `rmnet_shs` and `rmnet_perf` didn't compile on 6.18 (a softnet counter and two socket lookups changed), so the OnePlus 15's were shipped: its `rmnet_shs` lacks the `/proc/shs` files the stock `shsusrd` maps, which reconnected forever | Fixed in the OnePlus 13's sources (test-81; `rmnet_shs` from [walunt236's fork](https://github.com/walunt236/op13_kernel_6.18)) |
| OnePlus drivers | Five more of the OnePlus 13's own drivers failed on 6.18 and the OnePlus 15's were shipped: `mm_osvelte` (which the OnePlus 13's `zram_opt` and `uxmem_opt` link against), `shutdown_detect`, `io_metrics` (without its f2fs metrics); and the OnePlus 15's `memleak_detect` carries 6.12 copies of the slab structures and hooks the allocator | The OnePlus 13's build again; `memleak_detect` (debug only) left out; a build now fails when a driver falls back to the OnePlus 15's without review (test-81, from [walunt236's fork](https://github.com/walunt236/op13_kernel_6.18)) |
| GPU frequency | The SoC's own copies of the GPU governors registered `msm-adreno-tz` before the GPU driver, whose built-in one then failed: the GPU stayed at its boot frequency | The SoC's copies left out; the GPU driver's governor scales the GPU (test-71) |
| Flashing | A flashed `boot-full` stopped in fastboot (no AVB footer), then, with a footer, at the ColorOS logo before restarting into recovery: without boot's OS version and patch level in the footer, the phone's keystore saw a downgrade and wouldn't unlock `/data` | The AVB footer with the stock `boot`'s values; avbtool pinned and checked (test-86, values from [walunt236](https://github.com/walunt236/op13_kernel_6.18)) |
| Privacy | 6.18 dropped Android's netlink permission patches, so any app could read the Wi-Fi MAC and the LAN's neighbours; and a FUSE path with an invisible character in `Android/data` got past MediaProvider's checks, so apps could test which packages are installed | Android's netlink checks ported back; such FUSE names are refused in the kernel (test-82) |
| Wi-Fi | The OnePlus 13's own Wi-Fi driver (`qcacld`) didn't compile on 6.18 (three 6.13 interface changes), so the OnePlus 15's ran: a newer driver than the OnePlus 13's firmware and Wi-Fi configuration were made for, suspected in the failed suspends of [#5](https://github.com/palazik/op13_kernel_6.18/issues/5) | The OnePlus 13's builds again (test-87) |
| Reboot | The Wi-Fi platform driver (`cnss2`, the OnePlus 13's) calls the Wi-Fi driver (`qcacld`, the OnePlus 15's) through a callback the two trees declare with different types (`uint32_t` and an enum). Same ABI, so nothing warned, but kCFI hashes the type: every reboot, and every Wi-Fi firmware recovery, panicked | Both sides declare it with the Wi-Fi driver's type, and the build fails if that driver's callback changes again (test-81, from [walunt236](https://github.com/walunt236/op13_kernel_6.18)) |
| Charging | 6.18 added two USB charger types (`PD_SPR_AVS`, `PD_PPS_SPR_AVS`) before `APPLE_BRICK_ID` in the kernel's list, so its number moved from 9 to 11. The charger firmware (ADSP) still sends 6.6's numbers, and OnePlus' charger driver reads them as the kernel's: the 100 W brick on a non-OnePlus cable, which the firmware reports as 9, was taken for a plain USB port and charged at 500 mA | The driver turns the firmware's 9 into the kernel's `APPLE_BRICK_ID`, and the build checks the fix is there (test-95) |
| Modem (test-96) | The OnePlus 13 loader could assign disabled reserved memory to the modem on ColorOS 17.0.2.300 | Skip disabled regions during assignment and unassigned regions during teardown ([JlANBA](https://github.com/JlANBA/op13_kernel_6.18)) |
| Wi-Fi hotspot (test-96) | Channel switches could pass a null `wiphy` to the lock helpers | The tablet already uses the wireless device's `wiphy` in [vendor_fix618.py](scripts/vendor_fix618.py) |
| IPA (test-97) | A GSI channel start timeout could panic the kernel | Release the mutex and return an error ([walunt236](https://github.com/walunt236/op13_kernel_6.18)) |

## Building

Pushes to main run the full build. For manual builds, select the options above in GitHub Actions. Local builds need the toolchain and host packages listed in [build.yml](.github/workflows/build.yml). The kernel and driver inputs are pinned in [fetch.sh](scripts/fetch.sh). The build records source revisions in `src/pins.lock`.

```bash
bash scripts/fetch.sh         # pinned kernel and drivers, latest KernelSU sources
bash scripts/get_clang.sh     # optional on x86_64: Google's clang instead of the system's
bash scripts/build_gki.sh     # kernel
bash scripts/build_soc.sh     # SoC drivers
bash scripts/build_tp.sh      # Qualcomm techpacks
bash scripts/build_oplus.sh   # OnePlus boot drivers
bash scripts/build_extra.sh   # touch drivers
bash scripts/build_vendor.sh  # all other OnePlus drivers, and WALT
bash scripts/build_display.sh # the OnePlus 13's display driver
bash scripts/build_bootimg.sh # boot images
bash scripts/build_ak3.sh     # AnyKernel3-pad2p.zip
bash scripts/build_ksu_lkm.sh all # external KernelSU modules
```

Both workflows fetch the current default branch of [KowSU](https://github.com/KOWX712/KernelSU), [KernelSU](https://github.com/tiann/KernelSU) and [BakaSU](https://github.com/Baka-SU/BakaSU) at build time. The `build-ksu-lkm` workflow also supports building a single variant. Each artifact with LKMs includes `ksu-revisions.txt` listing the module filename, upstream commit and kernel release. For a repeat build, set `KOWSU_REV`, `KSU_OFFICIAL_REV` or `BAKASU_REV` to the corresponding full commit SHA before running `scripts/fetch.sh`.

Each CI run produces three images in its artifacts. Use `boot-full` for testing. The other two are diagnostic images:

| Image | Contents |
|:--|:--|
| `boot-full.img` | The full kernel with every driver |
| `boot.img` | The same, but drivers new to the port (audio, camera, Wi-Fi, charger and others) aren't loaded; stops at the boot animation |
| `diag-nolayer.img` | The bare kernel without the rebuilt drivers; reaches first-stage init, then restarts after about 15 seconds |

## Tools

- [`tools/heat.sh`](tools/heat.sh) — shows what keeps the tablet busy or warm (CPU and GPU load, temperatures, wakeups); run it as root on the tablet. Usage is in the script's header.
- [`tools/remote_payload.py`](tools/remote_payload.py) — extracts single partitions from an OTA zip over HTTP without downloading the whole package.

## Credits

- [palazik/op13_kernel_6.18](https://github.com/palazik/op13_kernel_6.18) provides the upstream SM8750 port.
- [KOWX712/KernelSU](https://github.com/KOWX712/KernelSU) provides the KowSU LKM.
- **[JiaqiLi404/android_kernel_618_for_sm8550](https://github.com/JiaqiLi404/android_kernel_618_for_sm8550)** — the Xiaomi 13 Pro (SM8550) 6.18 port this project is based on: its SoC adaptation, driver build approach, kernel changes and boot-image method.
- **[OnePlusOSS](https://github.com/OnePlusOSS)** — [android_kernel_oneplus_sm8850](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8850), [android_kernel_modules_and_devicetree_oneplus_sm8850](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850) and [android_kernel_modules_and_devicetree_oneplus_sm8750](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750).
- **[LineageOS/android_kernel_oneplus_sm8650-modules](https://github.com/LineageOS/android_kernel_oneplus_sm8650-modules)** — OnePlus' display extension for the OnePlus 12, used as a reference for the brightness interface.
- **[tiann/KernelSU](https://github.com/tiann/KernelSU)** — official KernelSU LKM.
- **[Baka-SU/BakaSU](https://github.com/Baka-SU/BakaSU)** — BakaSU LKM.
- **Qualcomm** — the SoC and techpack drivers.
- **Google** — [Android Common Kernel](https://android.googlesource.com/kernel/common), [clang](https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86) and [mkbootimg](https://android.googlesource.com/platform/system/tools/mkbootimg).
- **[JlANBA/op13_kernel_6.18](https://github.com/JlANBA/op13_kernel_6.18)** — the fix that makes `boot-full.img` flashable (a zstd-compressed driver layer that fits the 96 MB boot partition, and GKI's own kernel command line kept), the boot options built into the kernel as well as the image's header, the official KernelSU module build used from test-78 to test-88, the mm_osvelte panic fix (Rust ashmem, test-91) fgetpriority built in (test-91), and the AnyKernel3 zip that installs the kernel into the phone's own `boot` (test-93, after his `scripts/build_ak3.sh`).
- **[walunt236/op13_kernel_6.18](https://github.com/walunt236/op13_kernel_6.18)** — the performance tuning ([`perf/`](perf), [`tools/perf_tune.py`](tools/perf_tune.py)): its configuration, source changes, AutoFDO profile and NEON LZ4; the OnePlus 13's own `rmnet_shs`, `mm_osvelte`, `shutdown_detect` and `io_metrics` building again, the check for OnePlus 15 fallbacks and the check that the drivers' fixes landed; the charger's `/proc/charger/plc` and the display's vblank warnings gone, OnePlus drivers' log floods rate-limited (`scripts/vendor_fix.py`) and binder's -EAGAIN no longer logged as an error; the reboot panic (the Wi-Fi callback's kCFI type); the page-fault retry under the per-VMA lock; the netfilter extras (TTL/hop-limit rewriting, IPv6 NAT, ipset, addrtype); the backports of later kernels' fast paths, SLUB sheaves, BBML2 on Oryon, the modules left out, DAMON off and memcomp; kCFI off, the bootloader's `nohugevmalloc` and `stack_depot_disable=off` ignored, and hot text on a 64 KB boundary, later a 2 MB one; binder's debug messages off the transaction path; the software shadow call stack and the usercopy checks off; the flashable image's AVB properties (the stock boot's OS version and patch level); `k618_load` and `k618_probe` fixes (a stack over-read, a leak, unload and log races); and the fixed build locale (`LC_ALL` in `scripts/env.sh`).
- **Shaosu ([JlANBA/op13_hmbird_II_6.18](https://github.com/JlANBA/op13_hmbird_II_6.18))** — HMBird II's kernel side on 6.18: OnePlus' `oplus_bsp_sched_ext` ported from the OnePlus 15, its two kernel patches (BPF verifier, CFS guards) and its WALT and `sched_assist` fixes.
- **[maxsteeel/nomount](https://github.com/maxsteeel/nomount)** — NoMount, built in.
- **[osm0sis/AnyKernel3](https://github.com/osm0sis/AnyKernel3)** — the flashable zip's installer, with its arm64 tools ([Magisk](https://github.com/topjohnwu/Magisk)'s `magiskboot` and others).
- **[aerath-stuff/fgetpriority](https://github.com/aerath-stuff/fgetpriority)** — fgetpriority, built in.
- **[firelzrd/adios](https://github.com/firelzrd/adios)** (Masahito Suzuki) — the ADIOS I/O scheduler; **[google/bbr](https://github.com/google/bbr)** — BBRv3.
- **[palazik/android_kernel_common_oneplus_sm8750](https://github.com/palazik/android_kernel_common_oneplus_sm8750)** — the OnePlus 13 6.6 kernel this port starts from.

## License

GPL-2.0, like the kernel sources it builds. See [LICENSE](LICENSE).
