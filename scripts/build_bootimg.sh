#!/bin/bash
# build_bootimg.sh: the boot image to try with `fastboot boot` (it flashes nothing).
#
# Our module layer -- /lib/modules with the 6.18 modules (SoC, techpack, the kernel's own) and their
# lists, plus the batch loader's helper /k618_umh -- is built into the kernel as its initramfs. The
# kernel unpacks it AFTER the ramdisks the bootloader passes (tools/prep_common.sh, initramfs_last),
# so the phone's own vendor_boot and init_boot ramdisks run, with our modules and lists in place of
# the 6.6 ones. The device tree stays the stock one in vendor_boot. (The method is the reference
# port's: k618_bootimg.sh, k618_irbuild.sh.)
#
# No OS version or patch level in the header: the stock boot.img has none (init_boot carries them),
# and a different one would be a version change to the TEE.
#
# Output: out/boot/boot.img, plus what the lists left out in out/boot/*.txt.
set -e
. "$(dirname "$0")/env.sh"
B=$ROOT/out/boot
T=$B/stage
ST=$ROOT/device/op13/stock
REL=$(cat "$O/include/config/kernel.release")
# Daily-driver boot options: an oops in a driver is not a panic (panic=5 reboots cleanly on a real
# panic), the vendor's per-task area in task_struct (GKI sizes it at boot), no console on the debug
# UART, proxy execution off, Qualcomm's CMA use. Bring-up ramoops/pstore logging (op13_ramoops,
# ramoops.*, console_pin, loglevel=7, printk.devkmsg=on, log_buf_len=16M) and reboot hold
# (op13_hold_reboot, op13_deadline, panic=0) are disabled for daily use.
BASE="sysctl.kernel.panic_on_oops=0 panic=5 initcall_blacklist=qcom_geni_serial_init android_arch_task_struct_size=1024 sched_proxy_exec=0 erofs.reserved_pages=64 restrict_cma_redirect=false sysctl.kernel.sched_util_clamp_min_rt_default=0"
# driver_async_probe: the touch screen's drivers (scripts/build_extra.sh) probe in the background, so
# the batch loader does not wait on a touch controller that takes long or never answers. That alone
# was not enough: loading a module ends with async_synchronize_full(), so the batch still waited on
# that background probe, and when it oopsed (test-31) the boot stopped there for good.
# oplus_bsp_synaptics_tcm2.async_probe=1 (k618_load hands it to the module) sets the module's
# async_probe_requested, which skips that wait
# msm_drm.k618_bl_level=1433: the brightness the panel comes up with (the OnePlus 13 panels' own
# default, oplus,dsi-brightness-default-level 0x599 of 0xffe). Without OnePlus' unpublished display
# extension it stayed at full brightness (test-56)
CMDLINE=${CMDLINE:-op13_modload_tolerate=1 driver_async_probe=synaptics_tcm_spi,synaptics_tcm_hbp oplus_bsp_synaptics_tcm2.async_probe=1 msm_drm.k618_bl_level=1433 $BASE}
[ -f "$O/Module.symvers" ] || { echo "build_bootimg: build the kernel first"; exit 1; }
# an image without the SoC modules cannot get past the first stage: none at all, rather than one
# that only looks testable
[ -f "$S/Module.symvers" ] && [ "$(find "$S" -name '*.ko' | wc -l)" -ge 50 ] \
	|| { echo "build_bootimg: the SoC modules are missing (see the SoC build): no image"; exit 1; }
rm -rf "$B" && mkdir -p "$T/rd/lib/modules" "$T/mods/lib/modules/$REL/kernel" "$B/helpers"

# the batch loader (a module) and its helper (a static program: the first-stage ramdisk has no libc)
# (not the reference's k618_probe, which writes the log onto the rawdump partition: no image writes
# a partition of this phone -- pstore's console holds the log)
cp "$ROOT/modules/k618_load.c" "$B/helpers/"
echo "obj-m += k618_load.o" > "$B/helpers/Kbuild"
"${KMAKE[@]}" M="$B/helpers" modules > "$B/helpers/build.log" 2>&1 || { tail -20 "$B/helpers/build.log"; exit 1; }
clang --target=aarch64-linux-gnu -O2 -nostdlib -static -ffreestanding -fno-stack-protector \
	-fuse-ld=lld -Wl,--build-id=none -s -o "$T/rd/k618_umh" "$ROOT/modules/k618_umh.c"
chmod 755 "$T/rd/k618_umh"

# the modules: vendor ones (SoC, techpack, helpers) stripped and signed with the kernel's key --
# GKI's module protection refuses unsigned modules some of its symbols -- and the kernel's own from
# modules_install (already stripped and signed), where no vendor module has the same name
K=$T/mods/lib/modules/$REL/kernel
SIGN() { "$O/scripts/sign-file" sha256 "$O/certs/signing_key.pem" "$O/certs/signing_key.x509" "$1"; }
for f in $(find "$S" -name '*.ko') "$ROOT"/out/tpmods/*.ko "$ROOT"/out/oplusmods/*.ko "$ROOT"/out/extramods/*.ko "$ROOT"/out/vendormods/*.ko "$ROOT"/out/waltmods/*.ko "$B"/helpers/*.ko; do
	[ -f "$f" ] || continue
	llvm-strip --strip-debug -o "$K/$(basename "$f")" "$f"
	SIGN "$K/$(basename "$f")"
done
# Left out of the boot: qcom-dload-mode (Qualcomm's crash-dump switch). With it loaded, the phone's
# resets go through the crash-dump path and the RAM -- the ramoops log with it -- does not survive
# them (test-15: the same forced reset kept the log of the image without our modules and lost the
# full image's); its download_mode=0 even turns dump mode on until it probes. Without it the
# bootloader's own setting stands, as in the image without modules. Nothing depends on it.
# Also the SoC's GPU governors (governor_msm_adreno_tz, governor_gpubw_mon): KGSL (the OnePlus 15's)
# registers its own copies of both, built from its own headers (env.sh's soc_autoconf keeps those
# options from it). Loaded first, the SoC's took the name "msm-adreno-tz", KGSL's registration
# failed with -EINVAL and KGSL turned GPU frequency scaling off ("Failed to add adreno tz governor:
# -22", test-70). Nothing else uses them.
# And qcom_dynamic_ramoops: all it does is register a "ramoops" device from the DT's ramoops-region,
# and the built-in ramoops (op13_ramoops= / ramoops.* on the command line, prep_common.sh) has that
# device from the start: "cannot create duplicate filename '/devices/platform/ramoops'" and its
# probe failed every boot (test-70). Nothing depends on it.
for d in qcom-dload-mode governor_msm_adreno_tz governor_gpubw_mon qcom_dynamic_ramoops; do rm -f "$K/$d.ko"; done
# modules the boot cannot do without: a techpack that failed to link leaves them out without stopping
# its build (test-26 lost securemsm and msm_drm that way, and with them KeyMint and the display);
# dwc3-msm and usb_f_gsi: USB, adb
for m in smcinvoke_dlkm qseecom_dlkm si_core_module mem_object msm_drm msm_kgsl qcom_ice ufshcd-crypto-qti oplus_mdmfeature \
	dwc3-msm usb_f_gsi; do
	[ -f "$K/$m.ko" ] || { echo "build_bootimg: $m.ko is missing (see its build log): no image"; exit 1; }
done
vendor_n=$(ls "$K" | wc -l)
canon() { basename "$1" .ko | tr '-' '_'; }
declare -A HAVE
for f in "$K"/*.ko; do HAVE[$(canon "$f")]=1; done
gki_n=0
while read -r f; do
	[ -n "${HAVE[$(canon "$f")]}" ] && continue
	cp "$f" "$K/" && gki_n=$((gki_n + 1))
done < <(find "$ROOT/out/gki-staging" -name '*.ko')
echo "build_bootimg: $vendor_n vendor modules, $gki_n of the kernel's own"

# the kernel's built-in module lists: modprobe takes a dependency on a built-in driver as met
cp "$O/modules.builtin" "$O/modules.builtin.modinfo" "$T/mods/lib/modules/$REL/"
# the drivers new to the boot -- those scripts/build_vendor.sh brought over, WALT (build_walt.sh:
# the scheduler modules it needs are among build_vendor.sh's) and the SoC modules built only since
# build_soc.sh sets the options sun_perf leaves off (out/soc-forced.txt): in boot.img's layer
# unloaded, loaded last in boot-full.img's (mklists.py). One whose symbol versions differ is left out
# with what needs it, instead of costing the image (below)
NEW=$B/vendormods.list
cat "$ROOT/out/vendormods.list" "$ROOT/out/waltmods.list" "$ROOT/out/soc-forced.txt" 2>/dev/null | sort -u > "$NEW" || : > "$NEW"
# boot.img holds the new ones, less those both images load (device/op13/boot-load.txt)
NEW_BOOT=$B/vendormods-held.list
grep -vxF -f <(sed -e 's/#.*//' -e '/^[[:space:]]*$/d' "$ROOT/device/op13/boot-load.txt" 2>/dev/null) "$NEW" > "$NEW_BOOT" \
	|| cp "$NEW" "$NEW_BOOT"
for try in 1 2 3 4; do
	rm -rf "$T/rd/lib/modules" && mkdir -p "$T/rd/lib/modules"
	depmod -b "$T/mods" -F "$O/System.map" -e "$REL" 2> "$B/depmod.err" || true
	grep -v 'could not open modules.\(builtin\|order\)' "$B/depmod.err" | head -20 || true
	M=$T/mods/lib/modules/$REL
	cp "$K"/*.ko "$T/rd/lib/modules/"
	sed -e 's|kernel/|/lib/modules/|g' "$M/modules.dep" > "$T/rd/lib/modules/modules.dep"
	cp "$M/modules.alias" "$M/modules.softdep" "$M/modules.builtin" "$M/modules.builtin.modinfo" "$T/rd/lib/modules/"
	# boot.img: the new drivers in the layer, loaded by nothing (boot-full.img loads them, below)
	python3 -I "$ROOT/scripts/mklists.py" "$T/rd/lib/modules" "$ST" "$B" "$NEW_BOOT" hold
	# every versioned import of every module against its provider (the kernel or another module of the
	# layer): one that differs is refused at load, so no image (the reference's k618_stage_crc.py)
	set +e
	python3 -I "$REF/k618_stage_crc.py" "$O/Module.symvers" "$T/rd/lib/modules" > "$B/crc.txt"
	rc=$?
	set -e
	tail -12 "$B/crc.txt"
	[ $rc = 0 ] && break
	# only new drivers may go: anything else that differs stops the image as before
	bad=$(grep -v '^k618_stage_crc:' "$B/crc.txt" | grep -oE '^[^ :]+:' | tr -d ':' | sort -u)
	drop=
	for m in $bad; do
		grep -qx "$m" "$NEW" || { echo "build_bootimg: symbol versions differ (above): no image"; exit 1; }
		drop="$drop $m"
	done
	# with every module that needs one of them
	while :; do
		more=$(for d in $drop; do grep -E "[ /]$d\.ko( |\$)" "$M/modules.dep" | cut -d: -f1; done | xargs -r -n1 basename | sed 's/\.ko$//' | sort -u)
		new=$(comm -13 <(echo "$drop" | tr ' ' '\n' | sort -u) <(echo "$more" | sort -u))
		[ -z "$new" ] && break
		drop="$drop $new"
	done
	echo "build_bootimg: new drivers left out for their symbol versions:$drop" | tee -a "$B/vendor-dropped.txt"
	for d in $drop; do rm -f "$K/$d.ko"; done
	[ $try = 4 ] && { echo "build_bootimg: symbol versions still differ: no image"; exit 1; }
done

# boot-full.img: boot.img's layer with every driver build_vendor.sh brought over loaded too -- at the
# end of the batch, probing in the background (mklists.py). Apart, so a new driver that hangs in its
# init cannot cost the boot test.
cp -a "$T/rd" "$T/rd-full"
mkdir -p "$B/full"
python3 -I "$ROOT/scripts/mklists.py" "$T/rd-full/lib/modules" "$ST" "$B/full" "$NEW"

# the layer, built into the kernel: INITRAMFS_SOURCE set and the Image relinked (INITRAMFS_FORCE
# stays off, or the phone's own ramdisks would not be unpacked at all)
(cd "$T/rd" && find lib k618_umh | sort | cpio -o -H newc -R 0:0 --quiet) > "$B/initramfs.cpio"
(cd "$T/rd-full" && find lib k618_umh | sort | cpio -o -H newc -R 0:0 --quiet) > "$B/initramfs-full.cpio"
echo "build_bootimg: layer $(du -h "$B/initramfs.cpio" | cut -f1) uncompressed"
cp "$O/Module.symvers" "$B/Module.symvers.before"
# diag-nolayer.img: the same kernel without our modules, loading the phone's 6.6 ones (which it
# refuses, without op13_modload_tolerate): first-stage init gives up and reboots on its own within a
# minute or so -- if the kernel itself gets that far. It stays on the logo only if it does not.
python3 "$ROOT/src/mkbootimg/mkbootimg.py" --header_version 4 --kernel "$O/arch/arm64/boot/Image" \
	--cmdline "$BASE" -o "$B/diag-nolayer.img"
relink() {	# relink <initramfs> <image>
	"$C/scripts/config" --file "$O/.config" --set-str INITRAMFS_SOURCE "$1" -d INITRAMFS_FORCE
	"${KMAKE[@]}" olddefconfig > /dev/null
	"${KMAKE[@]}" -j"$J" Image > "$B/relink.log" 2>&1 || { tail -30 "$B/relink.log"; exit 1; }
	# the exports and their CRCs must stay what the modules were built against
	cmp -s <(awk -F'\t' '$3 == "vmlinux"' "$B/Module.symvers.before" | sort) <(sort "$O/vmlinux.symvers") \
		|| { echo "build_bootimg: the relinked kernel's exports differ from the modules' build"; exit 1; }
	python3 "$ROOT/src/mkbootimg/mkbootimg.py" --header_version 4 --kernel "$O/arch/arm64/boot/Image" \
		--cmdline "$CMDLINE" -o "$2"
}
relink "$B/initramfs-full.cpio" "$B/boot-full.img"
if [ "${BUILD_MINIMAL_BOOT:-0}" = 1 ]; then
	relink "$B/initramfs.cpio" "$B/boot.img"
fi
# back to a kernel without the layer, so the next module build sees the configuration it expects
"$C/scripts/config" --file "$O/.config" --set-str INITRAMFS_SOURCE ""
"${KMAKE[@]}" olddefconfig > /dev/null
echo "build_bootimg: $REL, $(ls "$T"/rd/lib/modules/*.ko | wc -l) modules in the layer"
ls -la "$B/boot.img" | awk '{print "build_bootimg: boot.img", $5, "bytes"}'
sha256sum "$B/boot.img" | cut -c1-16
