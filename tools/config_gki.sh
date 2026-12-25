#!/bin/bash
# config_gki.sh <kernel src> <out dir> [make args...]:
# 生成对齐 Google Android 17 GKI 6.18（android17-6.18-kg6）ABI 的内核配置，
# 启用 memcg v2、Droidspaces 容器支持及兼容 ABI 的性能调优。
set -e
C=$(cd "$1" && pwd); O=$2; shift 2
mkdir -p "$O"; O=$(cd "$O" && pwd)
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PERF=${OP13_PERF:-1}
MEMCOMP=${OP13_MEMCOMP:-0}
HMBIRD=${OP13_HMBIRD:-1}
if [ "$MEMCOMP" = 1 ] && [ "$PERF" != 1 ]; then
	echo "config_gki: OP13_MEMCOMP=1 requires OP13_PERF=1" >&2
	exit 1
fi

M="make -C $C O=$O ARCH=arm64 LLVM=1 LLVM_IAS=1 $*"
$M gki_defconfig > "$O/../gki-config.log" 2>&1

# 内核版本后缀：6.18.<n>$KNAME（不附带 git hash：scripts/env.sh 传入 LOCALVERSION=）。
# 默认自动匹配 Google android17-6.18-kg<N> KMI 代次，可通过 OP13_KNAME 覆盖。
KMI_GEN=$(awk -F= '/^KMI_GENERATION=/{gsub(/[^0-9]/, "", $2); print $2; exit}' "$C/build.config.constants" 2>/dev/null || true)
KMI_GEN=${KMI_GEN:-6}
KNAME=${OP13_KNAME:--android17-${KMI_GEN}-Gold_bug}

# 原厂二阶段期望加载但 gki_defconfig 默认未启用的树内模块。
GKI_MODS="MTD MTD_BLKDEVS MTD_BLOCK MTD_OOPS MTD_BLOCK2MTD MTD_OF_PARTS QCOM_PMIC_GLINK
	  UCSI_PMIC_GLINK USB_EHSET_TEST_FIXTURE IR_SPI IIO_BUFFER_CB
	  TLS PTP_1588_CLOCK_KVM DRM_LONTIUM_LT9611UXC COMMON_CLK_SCMI"
GKI_SELECTED="SND_SOC_HDMI_CODEC"

# Droidspaces 容器支持（CONFIG_SYSVIPC 字段通过 tools/patches/sysvipc-kabi.patch 放入
# task_struct 的 ANDROID_KABI_RESERVE(1..3)，确保结构体布局与 GKI ABI 100% 对齐）。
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

# 核心移植项 + Google GKI 6.18 memcg v2 + sched_ext ABI 对齐。
# 即使 OP13_HMBIRD=0 仍保持 CONFIG_SCHED_CLASS_EXT=y，以维持 task_struct 与 Google GKI 6.18
# 完全一致的布局（OP13_HMBIRD=0 时不会应用 HMBird 补丁、SELinux 规则或构建其模块）。
"$C/scripts/config" --file "$O/.config" $args -d STATIC_USERMODEHELPER \
	-e DEBUG_INFO_BTF -e MODULE_ALLOW_BTF_MISMATCH -e RD_ZSTD -e BPF_UNPRIV_DEFAULT_OFF \
	-e RUST -e GENDWARFKSYMS -d MODULE_SIG_SHA1 -e MODULE_SIG_SHA256 --set-val LOG_BUF_SHIFT 18 \
	--set-val IP_SET_MAX 65534 \
	-d HWMON -d CORESIGHT -e PID_IN_CONTEXTIDR -e CMDLINE_EXTEND \
	-e USB_CONFIGFS_RNDIS -e NOMOUNT -e FGETPRIORITY \
	-e SCHED_CLASS_EXT -d MEMCG_V1 -e OP13_MEMCG_V2 -e BLK_CGROUP_IOCOST \
	--set-str LOCALVERSION "$KNAME" -d LOCALVERSION_AUTO

# 兼容 ABI 的性能调优（perf/gki.conf）及可选的 memcomp 配置（perf/memcomp/gki.conf）。
PCONF=$ROOT/perf/gki.conf
if [ "$PERF" = 1 ] && [ "$MEMCOMP" = 1 ]; then
	PCONF=$O/../perf-gki.filtered.conf
	grep -vE '^[[:space:]]*-[-a-z]+[[:space:]]+ZRAM_' "$ROOT/perf/gki.conf" > "$PCONF"
	cat "$ROOT/perf/memcomp/gki.conf" >> "$PCONF"
fi
PERF_SW=
[ "$PERF" = 1 ] && PERF_SW=$(grep -vE '^[[:space:]]*(#|$)' "$PCONF" | tr '\n' ' ')
[ -n "$PERF_SW" ] && "$C/scripts/config" --file "$O/.config" $PERF_SW

$M olddefconfig >> "$O/../gki-config.log" 2>&1

# 校验核心移植、容器、memcg v2 及 Google GKI 6.18 ABI 必需的配置开关。
CHECK="BPF_UNPRIV_DEFAULT_OFF MEMCG OP13_MEMCG_V2 CPUSETS_V1 CGROUP_FREEZER CGROUP_CPUACCT BLK_CGROUP_IOCOST RD_ZSTD RUST ASHMEM MODVERSIONS GENDWARFKSYMS DEBUG_INFO_DWARF5 DEBUG_INFO_BTF MODULE_ALLOW_BTF_MISMATCH MODULE_SIG_SHA256 CMDLINE_EXTEND NOMOUNT FGETPRIORITY USB_CONFIGFS_RNDIS USB_F_RNDIS PID_IN_CONTEXTIDR SHADOW_CALL_STACK CFI HARDENED_USERCOPY FORTIFY_SOURCE LIST_HARDENED UBSAN UBSAN_TRAP BUG_ON_DATA_CORRUPTION STACKPROTECTOR_STRONG INIT_ON_ALLOC_DEFAULT_ON PREEMPT SCHED_PROXY_EXEC SCHED_CLASS_EXT EXT_GROUP_SCHED $CONTAINER_OPTS"
for c in $CHECK; do
	grep -q "^CONFIG_$c=y" "$O/.config" || { echo "config_gki: CONFIG_$c did not take"; exit 1; }
done
for c in STATIC_USERMODEHELPER HWMON CORESIGHT MEMCG_V1 PREEMPT_LAZY; do
	! grep -qE "^CONFIG_$c=[ym]" "$O/.config" || { echo "config_gki: CONFIG_$c must be disabled"; exit 1; }
done
if [ "$PERF" = 1 ]; then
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

echo "config_gki: ok ($(grep '^CONFIG_MODULE_SIG_HASH' "$O/.config")$([ "$PERF" = 1 ] && echo ", perf/gki.conf: $(grep -cvE '^[[:space:]]*(#|$)' "$PCONF") switches")$([ "$MEMCOMP" = 1 ] && echo ", memcomp"), hmbird $([ "$HMBIRD" = 1 ] && echo on || echo off), memcg v2, gki-abi kg${KMI_GEN})"
