#!/bin/bash
# config_gki.sh <kernel src> <out dir> [make args...]: gki_defconfig plus what the OP13 port needs.
set -e
C=$(cd "$1" && pwd); O=$2; shift 2
mkdir -p "$O"; O=$(cd "$O" && pwd)
M="make -C $C O=$O ARCH=arm64 LLVM=1 LLVM_IAS=1 $*"
$M gki_defconfig > "$O/../gki-config.log" 2>&1
# kernel-own modules the stock second stage loads that gki_defconfig lacks (as the reference;
# STM_PROTO_BASIC left out: it needs STM, which is a vendor module here)
# the kernel's name: 6.18.<n>$KNAME (no "-4k", no git hash: scripts/env.sh passes LOCALVERSION= so
# setlocalversion appends nothing)
KNAME=-Gold_bug
GKI_MODS="MTD MTD_BLKDEVS MTD_BLOCK MTD_OOPS MTD_BLOCK2MTD MTD_OF_PARTS QCOM_PMIC_GLINK
	  UCSI_PMIC_GLINK USB_EHSET_TEST_FIXTURE IR_SPI IIO_BUFFER_CB
	  TLS PTP_1588_CLOCK_KVM DRM_LONTIUM_LT9611UXC COMMON_CLK_SCMI"
# (clk-scmi: the kernel's own, stock loads it from vendor_dlkm and coresight's atclk is an SCMI
# clock -- the SoC repo's copy does not build for 6.18, without it coresight defers for ever, test-40)
# (atmel_mxt_ts and goodix_ts: the phone's are Qualcomm's touch-drivers techpack ones, build_vendor.sh)
# and the ones only a selector reaches: snd-soc-hdmi-codec (the LT9611UXC bridge above) -- y or m.
# Built-in usb_f_rndis (CONFIG_USB_CONFIGFS_RNDIS=y -> CONFIG_USB_F_RNDIS=y): Wi-Fi tablets such
# as OnePlus Pad 2 Pro (ro.carrier=wifi-only) set vendor.usb.rndis.func.name="rndis" and bind
# /config/usb_gadget/g1/functions/rndis.rndis for USB tethering instead of gsi.rndis.
# scripts/soc_fix.py drops the duplicate rndis.c from Qualcomm's usb_f_gsi so usb_f_gsi.ko links
# against the kernel's exported rndis_* symbols cleanly without modpost duplicate-symbol errors.
GKI_SELECTED="SND_SOC_HDMI_CODEC"
# Droidspaces container support (aligned with sm8750_Droidspaces fastbuild_6.6.89.yml:
# standard + native 6.18 NTSYNC + TMPFS_XATTR/POSIX_ACL). The WALT bridge uses
# task and group clamps. PID_NS safety guards for sched_assist/midas are in scripts/oplus_fix.py.
CONTAINER_OPTS="NAMESPACES PID_NS IPC_NS USER_NS SYSVIPC POSIX_MQUEUE DEVTMPFS
	UCLAMP_TASK UCLAMP_TASK_GROUP
	NETFILTER_XT_MATCH_ADDRTYPE NETFILTER_XT_TARGET_LOG NETFILTER_XT_MATCH_RECENT
	NETFILTER_XT_SET IP6_NF_NAT IP6_NF_TARGET_MASQUERADE IP_NF_TARGET_TTL IP6_NF_TARGET_HL
	IP_SET IP_SET_BITMAP_IP IP_SET_BITMAP_IPMAC IP_SET_BITMAP_PORT
	IP_SET_HASH_IP IP_SET_HASH_IPMARK IP_SET_HASH_IPPORT IP_SET_HASH_IPPORTIP
	IP_SET_HASH_IPPORTNET IP_SET_HASH_IPMAC IP_SET_HASH_MAC
	IP_SET_HASH_NETPORTNET IP_SET_HASH_NET IP_SET_HASH_NETNET
	IP_SET_HASH_NETPORT IP_SET_HASH_NETIFACE IP_SET_LIST_SET
	MACVLAN CFS_BANDWIDTH CGROUP_PIDS NTSYNC
	UNIX_DIAG PROC_CHILDREN TMPFS_XATTR TMPFS_POSIX_ACL"
args=""
for c in $GKI_MODS; do args="$args -m $c"; done
for c in $CONTAINER_OPTS; do args="$args -e $c"; done
# STATIC_USERMODEHELPER off: the reference's batch module loader is a usermode helper.
# MEMCG_V1: ColorOS mounts the v1 memory cgroup (test-45: "cgroup: Unknown subsys name 'memory'"),
# as the stock 6.6 kernel offers it; 6.18 has it behind its own option, off in gki_defconfig.
# Debug info and BTF as gki_defconfig and the stock kernel have them (DWARF5, zstd-compressed,
# DEBUG_INFO_BTF): BPF programs and tools read the kernel's types from /sys/kernel/btf/vmlinux.
# Symbol CRCs from DWARF (gendwarfksyms), as gki_defconfig has them: Rust needs it with MODVERSIONS
# (init/Kconfig), and with Rust go ashmem -- Android's, in Rust since 6.12 -- and the Rust binder
# module; genksyms here had turned all three off (olddefconfig, silently). SHA-256 module
# signatures: hosts with a strict crypto policy (RHEL 9) refuse to make SHA-1 ones.
# Built-in KernelSU disabled: pure GKI kernel, with out-of-tree LKM built by scripts/build_ksu_lkm.sh.
# CMDLINE_EXTEND: gki_defconfig's own command line (kvm-arm.mode=protected, bootconfig, ...) stays,
# with the boot image's and the bootloader's after it; otherwise the bootloader's replaced it, and a
# flashed image lost it (JlANBA/op13_kernel_6.18, 5bfd0de).
# HWMON and CORESIGHT off, PID_IN_CONTEXTIDR on, as 6.18.32's gki_defconfig had them and the
# stock 6.6 kernel does: the hardware-monitoring core and Qualcomm's CoreSight drivers are SoC
# modules here (hwmon.ko, coresight*.ko: the phone's vendor_dlkm list loads them, scripts/soc_fix.py
# builds hwmon.c). android17-6.18-lts' gki_defconfig builds HWMON in and the kernel's CoreSight as
# modules: duplicate exports for the SoC's hwmon and two coresight.ko.
$C/scripts/config --file "$O/.config" $args -d STATIC_USERMODEHELPER \
	-e DEBUG_INFO_BTF -e MODULE_ALLOW_BTF_MISMATCH -e MEMCG_V1 -e RD_ZSTD -e BPF_UNPRIV_DEFAULT_OFF \
	-e RUST -e GENDWARFKSYMS -d MODULE_SIG_SHA1 -e MODULE_SIG_SHA256 --set-val LOG_BUF_SHIFT 18 \
	--set-val IP_SET_MAX 65534 \
	-d HWMON -d CORESIGHT -e PID_IN_CONTEXTIDR -e CMDLINE_EXTEND \
	-e USB_CONFIGFS_RNDIS -e NOMOUNT -e FGETPRIORITY \
	--set-str LOCALVERSION "$KNAME" -d LOCALVERSION_AUTO
# The performance tuning's configuration (perf/gki.conf, OP13_PERF=1, the default)
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PERF=${OP13_PERF:-1}
HMBIRD=${OP13_HMBIRD:-1}
# Fengchi Gaming Kernel / HMBird II (OP13_HMBIRD=1, default): requires CONFIG_SCHED_CLASS_EXT.
# When disabled (OP13_HMBIRD=0), compile out sched_ext completely so no HMBird/SCX support exists.
if [ "$HMBIRD" = 1 ]; then
	$C/scripts/config --file "$O/.config" -e SCHED_CLASS_EXT
else
	$C/scripts/config --file "$O/.config" -d SCHED_CLASS_EXT
fi
# memcomp (OP13_MEMCOMP=1, perf/memcomp): no zram, so perf/gki.conf's zram switches cannot take: set
# and checked without them, and perf/memcomp/gki.conf after it
PCONF=$ROOT/perf/gki.conf
if [ "${OP13_MEMCOMP:-0}" = 1 ]; then
	[ "$PERF" = 1 ] || { echo "config_gki: memcomp comes with the performance tuning (OP13_PERF=1)"; exit 1; }
	PCONF=$O/../perf-gki.memcomp.conf
	{ grep -vE '^[[:space:]]*-[-a-z]+[[:space:]]+ZRAM_' "$ROOT/perf/gki.conf"; cat "$ROOT/perf/memcomp/gki.conf"; } > "$PCONF"
fi
PERF_SW=
[ "$PERF" = 1 ] && PERF_SW=$(grep -vE '^[[:space:]]*(#|$)' "$PCONF" | tr '\n' ' ')
[ -n "$PERF_SW" ] && $C/scripts/config --file "$O/.config" $PERF_SW
$M olddefconfig >> "$O/../gki-config.log" 2>&1
CHECK="BPF_UNPRIV_DEFAULT_OFF MEMCG_V1 RD_ZSTD RUST ASHMEM MODVERSIONS GENDWARFKSYMS DEBUG_INFO_DWARF5 DEBUG_INFO_BTF MODULE_ALLOW_BTF_MISMATCH MODULE_SIG_SHA256 CMDLINE_EXTEND NOMOUNT FGETPRIORITY USB_CONFIGFS_RNDIS USB_F_RNDIS $CONTAINER_OPTS"
for c in $CHECK; do
	grep -q "^CONFIG_$c=y" "$O/.config" || { echo "config_gki: CONFIG_$c did not take"; exit 1; }
done
if [ "$PERF" = 1 ]; then
	# every switch that did not take, then stop
	bad=$(grep -vE '^[[:space:]]*(#|$)' "$PCONF" | while read -r op name val; do
		case "$op" in
		-e) grep -q "^CONFIG_$name=y" "$O/.config" ;;
		-d) ! grep -qE "^CONFIG_$name=[ym]" "$O/.config" ;;
		--set-val) grep -qx "CONFIG_$name=$val" "$O/.config" ;;
		--set-str) grep -qx "CONFIG_$name=\"$val\"" "$O/.config" ;;
		esac || echo "$op $name $val ($(grep -E "^(# )?CONFIG_$name[= ]" "$O/.config" || echo "not in .config"))"
	done)
	[ -z "$bad" ] || { echo "config_gki: perf/gki.conf: did not take:"; echo "$bad"; exit 1; }
fi
grep -q '^CONFIG_CMDLINE=".*kvm-arm.mode=protected.*bootconfig' "$O/.config" \
	|| { echo "config_gki: gki_defconfig's command line is gone: $(grep '^CONFIG_CMDLINE=' "$O/.config")"; exit 1; }
for c in ANDROID_BINDER_IPC_RUST $GKI_MODS; do
	grep -q "^CONFIG_$c=m" "$O/.config" || { echo "config_gki: CONFIG_$c did not take"; exit 1; }
done
for c in $GKI_SELECTED; do
	grep -qE "^CONFIG_$c=[ym]" "$O/.config" || { echo "config_gki: CONFIG_$c did not take"; exit 1; }
done
grep -q '^# CONFIG_STATIC_USERMODEHELPER is not set' "$O/.config" || { echo "config_gki: STATIC_USERMODEHELPER still on"; exit 1; }
for c in HWMON CORESIGHT; do
	grep -q "^# CONFIG_$c is not set" "$O/.config" || { echo "config_gki: CONFIG_$c still on"; exit 1; }
done
grep -q '^CONFIG_PID_IN_CONTEXTIDR=y' "$O/.config" || { echo "config_gki: CONFIG_PID_IN_CONTEXTIDR did not take"; exit 1; }
if [ "$HMBIRD" = 1 ]; then
	grep -q '^CONFIG_SCHED_CLASS_EXT=y' "$O/.config" || { echo "config_gki: CONFIG_SCHED_CLASS_EXT did not take"; exit 1; }
else
	grep -q '^# CONFIG_SCHED_CLASS_EXT is not set' "$O/.config" || { echo "config_gki: CONFIG_SCHED_CLASS_EXT still on with OP13_HMBIRD=0"; exit 1; }
	! grep -q '^CONFIG_EXT_GROUP_SCHED=y' "$O/.config" || { echo "config_gki: CONFIG_EXT_GROUP_SCHED still on with OP13_HMBIRD=0"; exit 1; }
fi
echo "config_gki: ok ($(grep '^CONFIG_MODULE_SIG_HASH' "$O/.config")$([ "$PERF" = 1 ] && echo ", perf/gki.conf: $(grep -cvE '^[[:space:]]*(#|$)' "$ROOT/perf/gki.conf") switches")$([ "${OP13_MEMCOMP:-0}" = 1 ] && echo ", memcomp"), hmbird $([ "$HMBIRD" = 1 ] && echo on || echo off))"
