#!/bin/bash
# config_gki.sh <kernel src> <out dir> [make args...]:
# 生成对齐 Google Android 17 GKI 6.18（android17-6.18-kg6）ABI 的内核配置，
# 启用 memcg v2、Droidspaces 容器支持及兼容 ABI 的性能调优。
set -e
C=$(cd "$1" && pwd); O=$2; shift 2
mkdir -p "$O"; O=$(cd "$O" && pwd)
ROOT=$(cd "$(dirname "$0")/.." && pwd)
HMBIRD=${OP13_HMBIRD:-0}
STRICT_GKI=${OP13_STRICT_GKI:-1}
MEMCOMP=${OP13_MEMCOMP:-0}
_PERF_DEF=${OP13_PERF:-1}
BBR3=${OP13_BBR3:-$_PERF_DEF}
ADIOS=${OP13_ADIOS:-$_PERF_DEF}
AUTOFDO=${OP13_AUTOFDO:-$_PERF_DEF}
BACKPORTS=${OP13_BACKPORTS:-$_PERF_DEF}
if [ "$STRICT_GKI" = 1 ] && [ "$MEMCOMP" = 1 ]; then
	echo "config_gki: OP13_STRICT_GKI=1 cannot be combined with OP13_MEMCOMP=1" >&2
	exit 1
fi

M="make -C $C O=$O ARCH=arm64 LLVM=1 LLVM_IAS=1 $*"
$M gki_defconfig > "$O/../gki-config.log" 2>&1

# 内核版本后缀：6.18.<n>$KNAME（不附带 git hash：scripts/env.sh 传入 LOCALVERSION=）。
# 默认自动匹配 Google android17-6.18-kg<N> KMI 代次，可通过 OP13_KNAME 覆盖。
KMI_GEN=$(awk -F= '/^KMI_GENERATION=/{gsub(/[^0-9]/, "", $2); print $2; exit}' "$C/build.config.constants" 2>/dev/null || true)
KMI_GEN=${KMI_GEN:-6}
KNAME=${OP13_KNAME:--android17-6.18-kg${KMI_GEN}-Gold_Bug}

# 原厂二阶段期望加载但 gki_defconfig 默认未启用的树内模块。
# OP13_STRICT_GKI=1 时关闭 CONFIG_TLS（避免 netns_mib 从 112B 增长到 120B）。
GKI_MODS="MTD MTD_BLKDEVS MTD_BLOCK MTD_OOPS MTD_BLOCK2MTD MTD_OF_PARTS QCOM_PMIC_GLINK
	  UCSI_PMIC_GLINK USB_EHSET_TEST_FIXTURE IR_SPI IIO_BUFFER_CB
	  PTP_1588_CLOCK_KVM DRM_LONTIUM_LT9611UXC COMMON_CLK_SCMI"
[ "$STRICT_GKI" = 1 ] || GKI_MODS="$GKI_MODS TLS"
GKI_SELECTED="SND_SOC_HDMI_CODEC"

# Droidspaces 容器支持（CONFIG_SYSVIPC 字段通过 tools/patches/sysvipc-kabi.patch 放入
# task_struct 的 ANDROID_KABI_RESERVE(1..2) 单槽指针，确保结构体布局与 GKI ABI 100% 对齐）。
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
# OP13_STRICT_GKI=1 时保留 Google 官方 CONFIG_HWMON=y（含 NVME_HWMON/THERMAL_HWMON）与
# CONFIG_CORESIGHT=m（含 ETM4X/TRBE 及全部 9 项 TRBE 勘误），由 ACK 原生驱动接管以实现 10,113/10,113 全量 KMI。
SIG_ARGS="-d MODULE_SIG_SHA1 -e MODULE_SIG_SHA256"
HW_CS_ARGS="-d HWMON -d CORESIGHT"
if [ "$STRICT_GKI" = 1 ]; then
	SIG_ARGS="-e MODULE_SIG_SHA1 -d MODULE_SIG_SHA256"
	HW_CS_ARGS="-e HWMON -e NVME_HWMON -m CORESIGHT -m CORESIGHT_SOURCE_ETM4X -m CORESIGHT_TRBE"
fi
"$C/scripts/config" --file "$O/.config" $args -d STATIC_USERMODEHELPER \
	-e DEBUG_INFO_BTF -e MODULE_ALLOW_BTF_MISMATCH -e RD_ZSTD -e BPF_UNPRIV_DEFAULT_OFF \
	-e RUST -e GENDWARFKSYMS $SIG_ARGS --set-val LOG_BUF_SHIFT 18 \
	--set-val IP_SET_MAX 65534 \
	$HW_CS_ARGS -e PID_IN_CONTEXTIDR -e CMDLINE_EXTEND \
	-e USB_CONFIGFS_RNDIS -e NOMOUNT -e FGETPRIORITY \
	-e SCHED_CLASS_EXT -d MEMCG_V1 -e OP13_MEMCG_V2 -e BLK_CGROUP_IOCOST \
	--set-str LOCALVERSION "$KNAME" -d LOCALVERSION_AUTO

# 按独立开关筛选 perf/gki.conf（# @group: bbr3/adios/autofdo/backports/common）与可选的 memcomp 配置。
# OP13_STRICT_GKI=1 时自动过滤所有会改变 KMI 结构体/符号、CPU 勘误或 Google 默认硬化策略的开关。
PCONF=$O/../perf-gki.active.conf
python3 -I - "$ROOT/perf/gki.conf" "$ROOT/perf/memcomp/gki.conf" "$PCONF" \
	"$STRICT_GKI" "$MEMCOMP" "$BBR3" "$ADIOS" "$AUTOFDO" "$BACKPORTS" <<'PY'
import re, sys

gki_conf, memcomp_conf, out_conf, strict, memcomp, bbr3, adios, autofdo, backports = sys.argv[1:10]
enabled = {"common"}
if bbr3 == "1":
    enabled.add("bbr3")
if adios == "1":
    enabled.add("adios")
if autofdo == "1":
    enabled.add("autofdo")
if backports == "1":
    enabled.add("backports")

strict_drop = re.compile(
    r"^[ \t]*-[-a-z]+[ \t]+("
    r"IOSCHED_BFQ|BLK_WBT|BPF_STREAM_PARSER|KFENCE_SAMPLE_INTERVAL|DAMON|"
    r"RCU_LAZY_DEFAULT_OFF|USB4|NET_VENDOR_[A-Z0-9_]*|"
    r"SOCIONEXT_SYNQUACER_PREITS|[A-Z0-9_]*ERRATUM[A-Z0-9_]*"
    r")([ \t]|$)"
)
zram_drop = re.compile(r"^[ \t]*-[-a-z]+[ \t]+ZRAM_")

lines = []
group = "common"
with open(gki_conf, encoding="utf-8") as f:
    for raw in f:
        s = raw.strip()
        if s.startswith("# @group:"):
            group = s.split(":", 1)[1].strip()
            continue
        if not s or s.startswith("#"):
            continue
        if group not in enabled:
            continue
        if strict == "1" and strict_drop.match(raw):
            continue
        if memcomp == "1" and zram_drop.match(raw):
            continue
        lines.append(raw)

if memcomp == "1":
    with open(memcomp_conf, encoding="utf-8") as f:
        for raw in f:
            s = raw.strip()
            if s and not s.startswith("#"):
                lines.append(raw)

with open(out_conf, "w", encoding="utf-8") as f:
    f.writelines(lines)
PY
PERF_SW=$(grep -vE '^[[:space:]]*(#|$)' "$PCONF" | tr '\n' ' ')
[ -n "$PERF_SW" ] && "$C/scripts/config" --file "$O/.config" $PERF_SW

$M olddefconfig >> "$O/../gki-config.log" 2>&1

# 校验核心移植、容器、memcg v2 及 Google GKI 6.18 ABI 必需的配置开关。
SIG_CHECK=MODULE_SIG_SHA256
[ "$STRICT_GKI" = 1 ] && SIG_CHECK=MODULE_SIG_SHA1
CHECK="BPF_UNPRIV_DEFAULT_OFF MEMCG OP13_MEMCG_V2 CPUSETS_V1 CGROUP_FREEZER CGROUP_CPUACCT BLK_CGROUP_IOCOST RD_ZSTD RUST ASHMEM MODVERSIONS GENDWARFKSYMS DEBUG_INFO_DWARF5 DEBUG_INFO_BTF MODULE_ALLOW_BTF_MISMATCH $SIG_CHECK CMDLINE_EXTEND NOMOUNT FGETPRIORITY USB_CONFIGFS_RNDIS USB_F_RNDIS PID_IN_CONTEXTIDR SHADOW_CALL_STACK CFI HARDENED_USERCOPY FORTIFY_SOURCE LIST_HARDENED UBSAN UBSAN_TRAP BUG_ON_DATA_CORRUPTION STACKPROTECTOR_STRONG INIT_ON_ALLOC_DEFAULT_ON PREEMPT SCHED_PROXY_EXEC SCHED_CLASS_EXT EXT_GROUP_SCHED $CONTAINER_OPTS"
if [ "$STRICT_GKI" = 1 ]; then
	CHECK="$CHECK IOSCHED_BFQ BLK_ICQ BLK_WBT DAMON RCU_LAZY_DEFAULT_OFF ARM_ARCH_TIMER_OOL_WORKAROUND HWMON NVME_HWMON THERMAL_HWMON ARM64_ERRATUM_1902691 ARM64_ERRATUM_2038923 ARM64_ERRATUM_2064142 ARM64_ERRATUM_2119858 ARM64_ERRATUM_2139208 ARM64_ERRATUM_2224489 ARM64_ERRATUM_2253138 ARM64_WORKAROUND_TRBE_OVERWRITE_FILL_MODE ARM64_WORKAROUND_TRBE_WRITE_OUT_OF_RANGE"
fi
for c in $CHECK; do
	grep -q "^CONFIG_$c=y" "$O/.config" || { echo "config_gki: CONFIG_$c did not take"; exit 1; }
done
OFF_CHECK="STATIC_USERMODEHELPER MEMCG_V1 PREEMPT_LAZY"
if [ "$STRICT_GKI" = 1 ]; then
	OFF_CHECK="$OFF_CHECK BPF_STREAM_PARSER TLS"
	grep -qx 'CONFIG_KFENCE_SAMPLE_INTERVAL=500' "$O/.config" \
		|| { echo "config_gki: strict GKI requires CONFIG_KFENCE_SAMPLE_INTERVAL=500"; exit 1; }
	for m in USB4 CORESIGHT CORESIGHT_SOURCE_ETM4X CORESIGHT_TRBE CORESIGHT_LINKS_AND_SINKS; do
		grep -qx "CONFIG_${m}=m" "$O/.config" \
			|| { echo "config_gki: strict GKI requires CONFIG_${m}=m"; exit 1; }
	done
else
	OFF_CHECK="$OFF_CHECK HWMON CORESIGHT"
fi
for c in $OFF_CHECK; do
	! grep -qE "^CONFIG_$c=[ym]" "$O/.config" || { echo "config_gki: CONFIG_$c must be disabled"; exit 1; }
done
if [ -s "$PCONF" ]; then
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

echo "config_gki: ok ($(grep '^CONFIG_MODULE_SIG_HASH' "$O/.config"), perf: $(grep -cvE '^[[:space:]]*(#|$)' "$PCONF") switches [bbr3=$BBR3 adios=$ADIOS autofdo=$AUTOFDO backports=$BACKPORTS]$([ "$MEMCOMP" = 1 ] && echo ", memcomp"), hmbird $([ "$HMBIRD" = 1 ] && echo on || echo off), strict_gki $([ "$STRICT_GKI" = 1 ] && echo on || echo off), memcg v2, gki-abi kg${KMI_GEN})"
