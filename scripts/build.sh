#!/bin/bash
# build.sh: 统一构建入口，用于构建 OnePlus Pad 2 Pro (OPD2413) ACK 6.18 内核。
#
# 用法：
#   bash scripts/build.sh [选项]
#
# 选项：
#   --from <stage>          从指定阶段开始构建（默认：gki）
#   --to <stage>            在指定阶段结束后停止（默认：ak3）
#   --only <stage>          仅运行单个阶段
#   --reset-common          构建前将 src/common 重置为干净的 git HEAD
#   --with-ksu-lkm [var]    同时构建本地 KernelSU LKM（all|kowsu|kernelsu|bakasu）
#   --list                  按执行顺序列出所有阶段
#   -h, --help              显示此帮助信息
#
# 环境变量开关（默认值）：
#   OP13_HMBIRD=0           启用风驰游戏内核 / HMBird II（0 = 默认纯 WALT，开/关均保持 GKI ABI）
#   OP13_STRICT_GKI=1       对齐 Google KMI 基线（双层 10,113/10,113 KMI CRC、26 项结构体与默认硬化）
#   OP13_MEMCOMP=0          使用 memcomp 替代 zram（与 OP13_STRICT_GKI=1 互斥）
#   OP13_KNAME=             自定义内核版本后缀（默认：-android17-6.18-kg6-Gold_Bug）
#   OP13_LOGGER=0           启用 bring-up 阶段 ramoops/deadline/hold-reboot 日志器（1 = 调试模式）
#   OP13_BBR3=1             启用 BBRv3 拥塞控制与 fq 队列（严格 KMI 下自动使用零偏移兼容版）
#   OP13_ADIOS=1            启用 ADIOS I/O 调度器（严格 KMI 下同时保留 BFQ/BLK_ICQ/BLK_WBT）
#   OP13_AUTOFDO=1          启用编译器与代码生成优化（Oryon-1、Polly、AutoFDO、ARMv8 NEON LZ4）
#   OP13_BACKPORTS=1        启用上游热路径回移与系统调优（MM/FS/SLUB Sheaves/BBML2/RCU）
#   OP13_PERF=              兼容旧总开关（显式设为 0 时将 BBR3/ADIOS/AUTOFDO/BACKPORTS 默认置 0）
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
STAGES=(gki soc tp oplus extra vendor display bootimg ak3)

usage() {
	sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'
}

stage_index() {
	local target=$1 i
	for i in "${!STAGES[@]}"; do
		if [ "${STAGES[$i]}" = "$target" ]; then
			echo "$i"
			return 0
		fi
	done
	echo "build.sh: unknown stage '$target' (valid: ${STAGES[*]})" >&2
	exit 1
}

FROM=gki
TO=ak3
RESET_COMMON=0
KSU_LKM=

while [ "$#" -gt 0 ]; do
	case "$1" in
	--from)
		FROM=${2:?missing value for --from}
		shift 2
		;;
	--to)
		TO=${2:?missing value for --to}
		shift 2
		;;
	--only)
		FROM=${2:?missing value for --only}
		TO=$FROM
		shift 2
		;;
	--reset-common)
		RESET_COMMON=1
		shift
		;;
	--with-ksu-lkm)
		if [ "$#" -ge 2 ] && [[ "$2" != -* ]]; then
			KSU_LKM=$2
			shift 2
		else
			KSU_LKM=all
			shift
		fi
		;;
	--list)
		printf '%s\n' "${STAGES[@]}"
		exit 0
		;;
	-h|--help)
		usage
		exit 0
		;;
	*)
		echo "build.sh: unknown argument '$1'" >&2
		usage >&2
		exit 1
		;;
	esac
done

start_idx=$(stage_index "$FROM")
end_idx=$(stage_index "$TO")
if [ "$start_idx" -gt "$end_idx" ]; then
	echo "build.sh: --from '$FROM' comes after --to '$TO'" >&2
	exit 1
fi

if [ "$RESET_COMMON" = 1 ]; then
	echo "=== reset src/common ==="
	git -C "$ROOT/src/common" checkout -- .
	git -C "$ROOT/src/common" clean -fd
	rm -f "$ROOT/src/common/.op13_prep_stamp"
fi

t0=$(date +%s)
for ((i = start_idx; i <= end_idx; i++)); do
	s=${STAGES[$i]}
	echo "=== [$((i - start_idx + 1))/$((end_idx - start_idx + 1))] build_${s}.sh ==="
	bash "$ROOT/scripts/build_${s}.sh"
done

if [ -n "$KSU_LKM" ]; then
	echo "=== build_ksu_lkm.sh ($KSU_LKM) ==="
	bash "$ROOT/scripts/build_ksu_lkm.sh" "$KSU_LKM"
fi

echo "=== build.sh: finished in $(( $(date +%s) - t0 )) s ==="
