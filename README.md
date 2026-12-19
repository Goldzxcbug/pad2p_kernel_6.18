# OnePlus Pad 2 Pro · Linux 6.18

This OPD2413 (erhai, SM8750) port uses Android Common Kernel **6.18.68** and the [test-95 source changes](https://github.com/palazik/op13_kernel_6.18/commit/ddd6fdf70554be3c9fc86321293232638ddba22b) from palazik. The test number refers to the upstream OnePlus 13 release. This tablet build still needs on-device testing.

## Tablet support

- Pogo keyboard and touchpad, SuperVOOC, USB RNDIS tethering and the OPD2413 reboot fixes.
- Droidspaces and Anland support, including namespaces, Rust Binder, NTSYNC, IPv6 NAT and tmpfs extended attributes.
- The SM8750 Wi-Fi stack uses `qca_cld3_peach_v2`. The build excludes the SM8850 qcacld fallback.
- The low-memory and process statistics paths in `mm_osvelte` skip Rust ashmem objects.
- WALT and the HMBird II kernel driver build together. HMBird scheduling requires the proprietary ColorOS plugin `libhmbirdm.so`, which this repository does not distribute. WALT remains available without the plugin.
- The kernel includes NoMount and fgetpriority. KernelSU remains optional. The build supplies separate KowSU, official KernelSU and BakaSU modules. Use only one LKM from the matching build.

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

Both workflows enable performance tuning by default, including on pushes to main. The tablet keeps kCFI and modular Rust Binder. [The performance configuration](perf/gki.conf) enables module BTF for HMBird II and disables DAMON. The [19 backports](perf/backports) cover page management, filesystem operations, pipe wakeups, networking and block I/O.

| Workflow options | Local environment | Memory configuration |
|---|---|---|
| Default | `OP13_PERF=1 OP13_MEMCOMP=0` | OnePlus hybridswap and zram |
| Enable `perf` and `memcomp` | `OP13_PERF=1 OP13_MEMCOMP=1` | Experimental [memcomp](perf/memcomp) with LZ4, without zram |
| Disable both | `OP13_PERF=0 OP13_MEMCOMP=0` | Untuned kernel with zram |

Set both variables with `export` before building locally. Start with a clean ACK checkout when switching profiles because the kernel patches change source files. Match the options in the standalone LKM workflow to your boot image.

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
