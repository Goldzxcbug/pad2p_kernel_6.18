# OnePlus 13 · Linux 6.18

A port of Google's Android Common Kernel **6.18** to the **OnePlus 13** (Snapdragon 8 Elite, SM8750 / `sun`), with all of the phone's vendor drivers rebuilt for 6.18.

**Status:** boots to ColorOS 16 and ColorOS 17, 17.0.2.300 included (from test-96 on), with everything tested working. Latest build: **test-100** (2026-12-25) on 6.18.70, with KernelSU built in, walunt236's later performance work, fgetpriority, 100 W charging on any cable, the OnePlus 13's own Wi-Fi driver, HMBird II's kernel side and NoMount. It boots with SELinux enforcing. It installs with an AnyKernel3 zip that puts the kernel into your own `boot`. Builds are test releases.

| | |
|:--|:--|
| **Device** | OnePlus 13 (SM8750) |
| **Tested ROMs** | ColorOS 16.0.10 CN (stock kernel `6.6.118-android15-8`), ColorOS 17.0.1 and 17.0.2.300 (from test-96 on) |
| **Kernel** | ACK `android17-6.18-lts` at 6.18.70 (6.18.68 before test-99, 6.18.67 before test-89), built with LLVM 22 |
| **Root** | Official [KernelSU](https://github.com/tiann/KernelSU), built into the kernel (from test-89 on) |
| **Downloads** | [Releases](https://github.com/palazik/op13_kernel_6.18/releases) |

## Features

Everything below works on test-88.

- **Display and touch** — the OnePlus 13's own display driver with OnePlus' display extension: brightness, AOD and full-screen AOD
- **GPU** — Adreno 830, the OnePlus 13's GPU configuration, with GPU frequency scaling (`msm-adreno-tz`); screenshots and screen effects work
- **Video** — hardware encoding and decoding: screen recording, camera recording, video playback, Dolby Vision
- **Camera** — photos, video, flashlight, face unlock
- **Connectivity** — Wi-Fi (the OnePlus 13's own driver from test-87 on), mobile data, adb over USB
- **Fingerprint** — under-display fingerprint (FOD)
- **Scheduler** — Qualcomm's WALT scheduler and `walt` CPU governor, with OnePlus' scheduler modules (`sched_assist` and its group) and CPU close loop
- **HMBird II, kernel side** (from test-88 on) — OnePlus' `sched_ext` scheduler driver (`oplus_bsp_sched_ext`, from test-100 on the OnePlus 16's, which OnePlus wrote for 6.18, and the OnePlus 15's before that; both brought to the OnePlus 13 by Shaosu) with its kernel patches, in place of the OnePlus 13's `/proc`-only stub. The scheduler itself is a ColorOS plugin (`libhmbirdm.so`) that OnePlus ships only on its 6.12 phones, not in the OnePlus 13's ROM, and it isn't part of this kernel; without it the driver stays idle and the phone schedules with WALT as before
- **GEAS** — OnePlus' frame-aware performance controller for games, with its DDR and LLCC voting in the SoC's `bwmon` and `memlat` and its tuning files in `/proc/sys/geas`
- **Memory** — OnePlus' hybridswap and zram tuning, and the UX memory pool (`uxmem_opt`) ColorOS 17 uses
- **Battery and heat** — the phone suspends normally, and testers report no overheating; standby drain is still higher than stock ([below](#known-issues))
- **Charging** — wired fast charging up to 100 W with OnePlus' brick, also over a non-OnePlus cable (from test-95 on), and wireless charging
- **Performance tuning** (from test-81 on) — the ADIOS I/O scheduler, BBRv3, code tuned for the Oryon cores with AutoFDO, faster LZ4, and f2fs, memory and scheduler tunables ([below](#performance-tuning))
- **NoMount** (from test-81 on) — [NoMount](https://github.com/maxsteeel/nomount) is built in: with its meta module installed in KernelSU, modules' files are redirected inside the kernel instead of mounted over `/system` and `/vendor` (no extra mounts to detect); tmpfs has extended attributes and ACLs for meta modules too
- **fgetpriority** (from test-91 on) — [fgetpriority](https://github.com/aerath-stuff/fgetpriority) is built in: apps can no longer use `getpriority`, `setpriority` or `ioprio_get`/`ioprio_set` on another app's user ID to tell which apps are installed and running (root managers among them)
- **Root** — official KernelSU, built into the kernel from test-89 on (a module for `init_boot` up to test-88); KernelSU modules work as on any GKI kernel

## Known issues

- **Going back to stock `boot` on a ROM older than ColorOS 17.0.2.300 boot-loops into recovery** (test-92 on). test-92's image carries the patch level 2026-12-01; once it has booted, the keystore is at that level, and the ROM's own `boot` is a downgrade. Don't wipe `/data`: make your stock `boot.img` carry the same level with [`scripts/stock_boot.sh`](scripts/stock_boot.sh) (`bash scripts/stock_boot.sh boot.img`, needs python3, curl and openssl) and flash the `boot-spl2026-12-01.img` it writes. It's still the stock kernel, and no ROM update is needed.

- **Standby drain is higher than stock** (issue #5): about 70–90 mA with the screen off on test-95, against 47 mA on the stock kernel on the same Wi-Fi. Wi-Fi wakes the phone as often on both; the difference is that on 6.18 the SoC never reaches its deepest sleep (`aosd`, `cxsd` and `ddr` in `qcom_stats` stay at 0). test-99 puts two 6.18 power defaults back to 6.6's, which may be the cause; nobody has measured the drain with them yet.
- **A CoreSight clock warning floods the kernel log** (issue #5): `qdss already disabled` / `qdss already unprepared` from `funnel_runtime_suspend`, many times a second while the phone is awake. Being worked on.

Each release's notes list what changed and anything known to be broken in that build.

## Installing

From test-98 on, releases have the AnyKernel3 zip only. A boot image brings its own security patch level: on a ROM with an older one, the phone's keystore moves up to it, and going back to the ROM's own `boot` then fails to decrypt `/data`. The zip keeps your `boot`'s own level, on any ColorOS version.

### Flashing with the AnyKernel3 zip

`AnyKernel3-op13-testNN.zip` installs the same kernel without replacing your `boot` image: it takes the `boot` on your phone, puts this kernel into it and writes it back. Your `boot`'s header and AVB footer stay your ROM's own, so the security patch level always matches the ROM you're on, on any ColorOS version. Going back is a plain flash of your stock `boot`, and the zip saves it for you to `Download/boot-stock_a.img` (or `_b`) when the `boot` it replaces is a stock one.

Flash it from Android with a kernel flasher app (root needed: for example [Kernel Flasher](https://github.com/capntrips/KernelFlasher) or Horizon Kernel Flasher), or from TWRP (Install → the zip). It flashes the active slot. Every build flashes the zip onto two test images (one like the stock `boot`) in CI and checks the result ([`scripts/test_ak3.sh`](scripts/test_ak3.sh)). Tested on phones: it boots on ColorOS 16.0.10 and 17.0.1 (test-93) and 17.0.2.300 (test-96), and flashing the stock `boot` back returns to the 6.6 kernel without a boot loop.

If you flashed `boot-full` test-92 on a ROM older than 17.0.2.300, your keystore is at 2026-12-01: flash the zip on top of the `boot-spl2026-12-01.img` that [`scripts/stock_boot.sh`](scripts/stock_boot.sh) makes from your stock `boot`, not on the plain stock one.

### Boot images (`boot-full-testNN.img`, up to test-97)

They run once from RAM with `fastboot boot boot-full-testNN.img`, or can be flashed to `boot` (from test-86 on). They carry the patch level 2026-12-01 from test-92 on: on a ROM older than ColorOS 17.0.2.300, see [Known issues](#known-issues) before going back to the stock `boot`.

### Root (KernelSU)

From test-89 on, the official KernelSU (its latest `main` at build time) is built into the kernel: install the KernelSU manager app from its [releases](https://github.com/tiann/KernelSU/releases) (or its latest CI build), and boot the kernel. Nothing to patch.

If you rooted test-78 to test-88 with a patched `init_boot` (KernelSU as a module), flash your stock `init_boot` back first: KernelSU must not load a second time as a module on top of the built-in one. Get it from your ROM's OTA package or with [`tools/remote_payload.py`](tools/remote_payload.py).

For NoMount, install its meta module ([releases](https://github.com/maxsteeel/nomount/releases)) in the KernelSU manager; the kernel side is built in from test-81 on.

Up to test-76, KernelSU ([BakaSU](https://github.com/Baka-SU/BakaSU)) was built in, with its own manager app; test-78 to test-88 loaded the official one as a module from a patched `init_boot`.

## Reporting problems

Logs from the running phone, with root:

```bash
adb shell "su -c 'logcat -b all -d -v threadtime'" > logcat.txt
adb shell "su -c 'dmesg'" > dmesg.txt
```

If the phone hangs or never finishes booting, restart it with Power + Volume Up and boot your normal kernel, then save the 6.18 kernel's log if it survived the restart:

```bash
adb shell "su -c 'cat /sys/fs/pstore/console-ramoops*'" > log.txt
```

For boot problems the regular image can't log, the bring-up logger can be built in: run the workflow with `logger` checked (`gh workflow run build.yml -f logger=true`). It keeps the whole boot's log in RAM across a Power + Volume Up restart, dumps the stuck tasks if Android hasn't started after 60 seconds, and holds restarts and panics on the current screen so the log isn't lost. In that log, `op13:` lines show where the boot got stuck, and `k618_load:` lines show which driver was loading.

## How it works

Drivers built for a 6.6 kernel can't load on 6.18, so most of the work is rebuilding the phone's drivers (over 700 of them) for 6.18. Every build checks each driver's imports against the module that provides them.

1. **Kernel** — Google's ACK 6.18, with the hooks and 6.6 behaviour the vendor drivers rely on ([`tools/prep_common.sh`](tools/prep_common.sh)) and its configuration ([`tools/config_gki.sh`](tools/config_gki.sh)).
2. **SoC drivers** — clocks, pin control, interconnects, power, IOMMU, storage, USB, PCIe and more, from OnePlus' SM8850 (OnePlus 15) kernel tree, which also covers the SM8750. Adapted to 6.18 following the Xiaomi 13 Pro port ([`scripts/build_soc.sh`](scripts/build_soc.sh), [`configs/op13_overrides.bzl`](configs/op13_overrides.bzl)).
3. **Qualcomm techpacks** — display, GPU, DSPs, secure world and other multimedia drivers ([`scripts/build_tp.sh`](scripts/build_tp.sh), [`scripts/tp_op13_fix.py`](scripts/tp_op13_fix.py)).
4. **OnePlus drivers** — built from OnePlus' own build definitions: the OnePlus 13's sources first, the OnePlus 15's for anything that doesn't build from them, with the 6.18 API changes applied ([`scripts/build_vendor.sh`](scripts/build_vendor.sh), [`scripts/vendor_fix618.py`](scripts/vendor_fix618.py), [`scripts/oplus_fix.py`](scripts/oplus_fix.py)). The display driver is the OnePlus 13's own, with OnePlus' extension ([`scripts/build_display.sh`](scripts/build_display.sh)).
5. **Boot image** ([`scripts/build_bootimg.sh`](scripts/build_bootimg.sh)) — the drivers and their load lists are packed into the kernel as an extra initramfs, unpacked after the phone's own ramdisks. They replace the 6.6 drivers without changing `vendor_boot`, `init_boot` or `vendor_dlkm`, which is why a single `fastboot boot` can run the whole kernel. A small loader (`k618_load`) loads the second-stage drivers right after the first stage.

The phone's stock device tree (in `vendor_boot`) stays in use, so every driver has to match OnePlus' SM8750 device tree.

### Performance tuning

From test-81 on, the kernel is built with the performance tuning from [walunt236's fork](https://github.com/walunt236/op13_kernel_6.18) ([`perf/`](perf), [`tools/perf_tune.py`](tools/perf_tune.py)). It's on by default; the workflow's `perf` input turns it off (`gh workflow run build.yml -f perf=false`).

| Area | What changes |
|:--|:--|
| Code generation | Tuned for the Oryon cores (`-mcpu=oryon-1`), `-O3` on the kernel's hot paths (scheduler, memory, f2fs, networking, binder, locking) and on 17 vendor drivers (WALT, GPU, display, mobile data, Wi-Fi, touch), AutoFDO with a profile recorded on a OnePlus 13, 16-byte function alignment, the hot functions in their own 2 MB block (from test-95 on), binder's debug messages off the transaction path (from test-95 on) |
| Storage | [ADIOS](https://github.com/firelzrd/adios) as the default I/O scheduler; f2fs with ATGC, merged background GC and shorter urgent-GC sleeps; LZ4 decompression with NEON (EROFS, zram) |
| Network | BBRv3 with `fq` as the default TCP congestion control |
| Memory | zram with lz4 (lz4hc for recompression), DAMON off (from test-89 on: its background thread kept a core busy), a lower dentry-cache pressure, SLUB per-CPU sheaves for the busiest caches (dentry, file, socket buffer, anon_vma, pid, vmap, radix tree; from test-89 on), and from test-97 on for every kmalloc cache up to 2 KB and the general caches; huge vmalloc mappings and no stack depot although the bootloader asks otherwise (`nohugevmalloc`, `stack_depot_disable=off`; from test-90 on); page faults that wait for I/O retry under the per-VMA lock instead of `mmap_lock` (Barry Song's series, under review upstream); `madvise`'s cold, pageout and willneed calls, which Android uses to prefetch and to reclaim background apps, under the per-VMA lock too (from test-98 on) |
| Scheduling | 6.18's lazy preemption, `NEXT_BUDDY` and `LB_MIN`, lazy RCU callbacks off the busy CPUs, power-efficient workqueues |
| Backports (from test-89 on) | Fast paths from Linux 6.19 to 7.4 ([`perf/backports`](perf/backports)): contiguous page clearing (`folio_zero_user`, arm64 `clear_pages`), CONT_PTE-batched vmalloc mappings, batched MGLRU young-bit clearing, batched file-folio unmapping and order-0 page freeing, `zs_free` lock contention, pipe page preallocation and EPOLLET wakeups, poll tables, the pid map lock, `namei` and open's dentry references, file-lock flags, the per-CPU bio cache, iomap, AccECN; and Oryon treated as BBML2 without TLB conflict aborts, so the kernel's linear map uses block mappings |
| Drivers left out (from test-89 on) | 45 modules the OnePlus 13 never loads ([`device/op13/mods-drop.txt`](device/op13/mods-drop.txt)): the Wi-Fi drivers for other chips (47 MB), `icnss2`, other chipsets' clocks and pins, CAN, 6LoWPAN, 802.15.4, MACsec, and debug modules |
| Overhead | Debug and hardening options with a cost on hot paths off (UBSAN, `FORTIFY_SOURCE`, list hardening, `init_on_alloc`, page shuffling, the usercopy checks, compiled out from test-95 on; KASAN, which never ran on these cores (no MTE), KFENCE, and SLUB's freelist obfuscation and randomisation, compiled out from test-97 on; SLUB's debug code and allocation profiling, built in but never on, compiled out from test-100 on; kCFI from test-90 on and the software shadow call stack from test-95 on, as PAC signs return addresses on every core; PAC, BTI and the stack protector stay), a larger SELinux access cache, other CPUs' errata, and subsystems nothing on the phone loads |

Also from the fork: KernelSU built in and every source but the kernel itself at its latest commit (test-89 on); and, off by default, memcomp ([`perf/memcomp`](perf/memcomp)), which keeps reclaimed memory compressed in RAM in place of zram (the workflow's `memcomp` input; experimental). Left out from the fork: ThinLTO (its links ran GitHub's 16 GB runner out of memory three times, even with 32 GB of swap; module symbol versions stay on with it gone), instrumented PGO (it needs a profile recorded on the phone), lazy IOMMU flushing (the stock kernel flushes strictly, and mobile data runs through the SMMU), the LZ4-compressed driver layer (zstd keeps `boot-full` well inside the 96 MB partition), its drop of `oplus_bsp_sched_ext` (HMBird II's driver here), and its build and CI changes. Its ADIOS and BBRv3 patches are rebased onto 6.18.67. NoMount and tmpfs extended attributes aren't part of the tuning: every build has them.

### Notable fixes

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
| Boot (ColorOS 17.0.2.300) | 17.0.2.300's dtbo shrinks the modem's memory and disables its second DSM partition (`dsm_partition_2_region@89300000`). A disabled reserved-memory node is not reserved, so its 10.5 MB went to Linux, but the modem loader (`qcom_q6v5_pas`) still handed it to the modem when the modem started, about 9.5 s in: Linux's next access to those pages took a synchronous external abort and the phone stopped at the OnePlus logo | Disabled memory regions are not given to the modem; older ROMs disable none, so nothing changes there (test-96, analysis and fix by [JlANBA](https://github.com/JlANBA/op13_kernel_6.18)) |
| Wi-Fi hotspot | 6.7 dropped `wireless_dev`'s mutex; qcacld's 6.7+ `hdd_wiphy_lock()` took only the `wiphy` argument, and the hotspot's channel-switch paths pass none: `wiphy_lock(NULL)`, a panic when the hotspot changes channel | The `wdev`'s `wiphy` is locked (test-96, from [JlANBA](https://github.com/JlANBA/op13_kernel_6.18)) |
| Mobile data | IPA's GSI driver called `BUG()` when a data channel didn't start in time, a kernel panic instead of an error (walunt236) | The start timeout is returned as an error; every caller already handles it (test-97 on) |
| Power | Two defaults differ from 6.6: `fw_devlink` is `rpm`, which keeps a device's suppliers powered while it is active (6.6: `on`), and a power domain the bootloader left on stays on until a callback Qualcomm's clock drivers never get | `fw_devlink=on` on the kernel command line, and the clock drivers' power domains opt out (test-98); effect on standby drain not measured yet ([#5](https://github.com/palazik/op13_kernel_6.18/issues/5)) |
| Memory | The batched young-bit backport (from test-89 on) didn't skip the page-table entries it had already handled, so reclaim counted a large folio's mappings many times over | The handled entries are skipped, as in mainline (test-99) |
| Memory | The slab allocator's per-CPU bookkeeping (sheaves, on nearly every cache from test-97 on) was charged to the cgroup of whichever app was running when it was allocated | It is no longer charged to the app (test-100, from [walunt236](https://github.com/walunt236/op13_kernel_6.18)) |
| Kernel log | The haptics driver logged its debug messages as errors, and `smcinvoke` an expected case | Both are debug messages again (test-98, from [JlANBA](https://github.com/JlANBA/op13_kernel_6.18)) |

## Building

Builds run in [GitHub Actions](https://github.com/palazik/op13_kernel_6.18/actions), started by hand (`gh workflow run build.yml --ref dev`); about 35 minutes with a warm cache. To build locally on an x86_64 or arm64 Linux host with LLVM 22:

```bash
bash scripts/fetch.sh         # the kernel at its pinned commit, the other sources at their latest (src/pins.lock)
bash scripts/get_clang.sh     # optional on x86_64: Google's clang instead of the system's
bash scripts/build_gki.sh     # kernel
bash scripts/build_soc.sh     # SoC drivers
bash scripts/build_tp.sh      # Qualcomm techpacks
bash scripts/build_oplus.sh   # OnePlus boot drivers
bash scripts/build_extra.sh   # touch drivers
bash scripts/build_vendor.sh  # all other OnePlus drivers, and WALT
bash scripts/build_display.sh # the OnePlus 13's display driver
bash scripts/build_bootimg.sh # driver layer and boot-full.img
bash scripts/build_ak3.sh     # the AnyKernel3 zip, from boot-full.img
```

From test-98 on, a CI run's artifacts hold the AnyKernel3 zip, the drivers and the build logs, but no boot images; `boot-full.img` is only a step on the way to the zip.

## Tools

- [`tools/heat.sh`](tools/heat.sh) — shows what keeps the phone busy or warm (CPU and GPU load, temperatures, wakeups); run it as root on the phone. Usage is in the script's header.
- [`tools/remote_payload.py`](tools/remote_payload.py) — extracts single partitions from an OTA zip over HTTP without downloading the whole package.

## Credits

- **[JiaqiLi404/android_kernel_618_for_sm8550](https://github.com/JiaqiLi404/android_kernel_618_for_sm8550)** — the Xiaomi 13 Pro (SM8550) 6.18 port this project is based on: its SoC adaptation, driver build approach, kernel changes and boot-image method.
- **[OnePlusOSS](https://github.com/OnePlusOSS)** — [android_kernel_oneplus_sm8850](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8850), [android_kernel_modules_and_devicetree_oneplus_sm8850](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850) and [android_kernel_modules_and_devicetree_oneplus_sm8750](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750).
- **[LineageOS/android_kernel_oneplus_sm8650-modules](https://github.com/LineageOS/android_kernel_oneplus_sm8650-modules)** — OnePlus' display extension for the OnePlus 12, used as a reference for the brightness interface.
- **[tiann/KernelSU](https://github.com/tiann/KernelSU)** — KernelSU, built into the kernel (a module for `init_boot` from test-78 to test-88).
- **[Baka-SU/BakaSU](https://github.com/Baka-SU/BakaSU)** — the KernelSU built into the kernel up to test-76.
- **Qualcomm** — the SoC and techpack drivers.
- **Google** — [Android Common Kernel](https://android.googlesource.com/kernel/common), [clang](https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86) and [mkbootimg](https://android.googlesource.com/platform/system/tools/mkbootimg).
- **[JlANBA/op13_kernel_6.18](https://github.com/JlANBA/op13_kernel_6.18)** — the fix that makes `boot-full.img` flashable (a zstd-compressed driver layer that fits the 96 MB boot partition, and GKI's own kernel command line kept), the boot options built into the kernel as well as the image's header, the official KernelSU module build used from test-78 to test-88, the mm_osvelte panic fix (Rust ashmem, test-91) fgetpriority built in (test-91), the AnyKernel3 zip that installs the kernel into the phone's own `boot` (test-93, after his `scripts/build_ak3.sh`), and the ColorOS 17.0.2.300 boot fix (the modem's disabled memory region) and the Wi-Fi hotspot channel-switch fix (test-96), and the haptics and `smcinvoke` log messages (test-98).
- **[walunt236/op13_kernel_6.18](https://github.com/walunt236/op13_kernel_6.18)** — the performance tuning ([`perf/`](perf), [`tools/perf_tune.py`](tools/perf_tune.py)): its configuration, source changes, AutoFDO profile and NEON LZ4; the OnePlus 13's own `rmnet_shs`, `mm_osvelte`, `shutdown_detect` and `io_metrics` building again, the check for OnePlus 15 fallbacks and the check that the drivers' fixes landed; the charger's `/proc/charger/plc` and the display's vblank warnings gone, OnePlus drivers' log floods rate-limited (`scripts/vendor_fix.py`) and binder's -EAGAIN no longer logged as an error; the reboot panic (the Wi-Fi callback's kCFI type); the page-fault retry and `madvise` under the per-VMA lock; the netfilter extras (TTL/hop-limit rewriting, IPv6 NAT, ipset, addrtype); the backports of later kernels' fast paths, SLUB sheaves, BBML2 on Oryon, the modules left out, DAMON off and memcomp; kCFI, KASAN, KFENCE and SLUB's freelist hardening off, SLUB sheaves for every kmalloc cache, IPA's GSI channel-start timeout returned as an error instead of a panic, the bootloader's `nohugevmalloc` and `stack_depot_disable=off` ignored, and hot text on a 64 KB boundary, later a 2 MB one; binder's debug messages off the transaction path; the software shadow call stack and the usercopy checks off; the flashable image's AVB properties (the stock boot's OS version and patch level); `k618_load` and `k618_probe` fixes (a stack over-read, a leak, unload and log races); and the fixed build locale (`LC_ALL` in `scripts/env.sh`).
- **Shaosu ([JlANBA/op13_hmbird_II_6.18](https://github.com/JlANBA/op13_hmbird_II_6.18))** — HMBird II's kernel side on 6.18: OnePlus' `oplus_bsp_sched_ext` ported from the OnePlus 15 and, from test-100 on, the OnePlus 16, its two kernel patches (BPF verifier, CFS guards) and its WALT and `sched_assist` fixes.
- **[maxsteeel/nomount](https://github.com/maxsteeel/nomount)** — NoMount, built in.
- **[osm0sis/AnyKernel3](https://github.com/osm0sis/AnyKernel3)** — the flashable zip's installer, with its arm64 tools ([Magisk](https://github.com/topjohnwu/Magisk)'s `magiskboot` and others).
- **[aerath-stuff/fgetpriority](https://github.com/aerath-stuff/fgetpriority)** — fgetpriority, built in.
- **[firelzrd/adios](https://github.com/firelzrd/adios)** (Masahito Suzuki) — the ADIOS I/O scheduler; **[google/bbr](https://github.com/google/bbr)** — BBRv3.
- **[palazik/android_kernel_common_oneplus_sm8750](https://github.com/palazik/android_kernel_common_oneplus_sm8750)** — the OnePlus 13 6.6 kernel this port starts from.

## License

GPL-2.0, like the kernel sources it builds. See [LICENSE](LICENSE).
