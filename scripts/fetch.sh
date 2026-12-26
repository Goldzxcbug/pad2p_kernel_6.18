#!/bin/bash
# 拉取固定版本的内核/驱动源码输入以及最新的 KernelSU 源码。
# --lkm-only [all|kowsu|kernelsu|bakasu] 跳过 vendor 与 boot 镜像相关源码。
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

# 路径 | 仓库 URL | 固定提交 [| 镜像地址：主 URL 无响应时尝试拉取相同提交]
HMBIRD=${OP13_HMBIRD:-0}
GKI_INPUTS=(
	"src/fgetpriority|https://github.com/aerath-stuff/fgetpriority.git|a02e9b38495a9e6fddc6452e6ea7fc273e871c67"
	# ACK android17-6.18-lts（6.18.70，test-99；此前为 6.18.68，32ad3c73f569）
	"src/common|https://android.googlesource.com/kernel/common|8591b9b10dc02509971fa67932853ada7342e29a"
	"ref_8550|https://github.com/JiaqiLi404/android_kernel_618_for_sm8550.git|c3956156ce7c4193c451dfda531fad72d35bfebb"
)
if [ "$HMBIRD" = 1 ]; then
	GKI_INPUTS=(
		# OnePlus 16 原生 Linux 6.18 HMBird II 驱动（若需回退旧 OnePlus 15 移植版可使用 32a0b0273db9384a32d97da8629c2b2e2e248566）
		"src/hmbird|https://github.com/JlANBA/op13_hmbird_II_6.18.git|97fb73ff63b78d5ac3c6180cf4846e1ca007f2d6"
		"${GKI_INPUTS[@]}"
	)
fi
INPUTS=(
	# AnyKernel3 主分支脚本及独立的 64 位工具二进制。
	"src/AnyKernel3|https://github.com/osm0sis/AnyKernel3.git|41f04bdb4ee30a44e429c2c1131d5e8bb32b15f1"
	"src/AnyKernel3-arm64|https://github.com/osm0sis/AnyKernel3.git|cc7d2cee9b1b4298f6ab8666eb4486dea342748c"
	"src/soc|https://github.com/OnePlusOSS/android_kernel_oneplus_sm8850.git|fc30e54174d254ff7f33622a9278e4435f6718d2"
	"src/mods8850|https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850.git|5ab2a689ff87d7d28c511f1762cf41c1b90d965a"
	"src/mods8750|https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750.git|d50b305f7da9e14715a25120a4ac7b1a4b8b97c3"
	"src/mkbootimg|https://android.googlesource.com/platform/system/tools/mkbootimg|f5c284e8998dd8a085cf027bb518b6c2b84cf744"
	# Qualcomm 的 touch-drivers techpack（OnePlus 开源包中未包含：qts、st_fts、focaltech_fts、
	# Qualcomm goodix_ts 与 atmel_mxt_ts）：对应 tag LA.VENDOR.15.4.0.r1-21700-pakala.QSSI16.0（SM8750）。
	# CodeLinaro 曾连续数小时不可达（2026-12-10），此处配置了合并了相同提交历史的 GitHub 镜像仓库
	# （Git commit ID 唯一标识内容，确保检出完全一致的代码树）
	"src/touch-drivers|https://git.codelinaro.org/clo/la/platform/vendor/opensource/touch-drivers.git|f76c4b66c30efea9b43a604143bbbec6b75089c4|https://github.com/Crisp-los/android_kernel_xiaomi_sm8750-modules.git"
)

fetch() {
	local path=$1 url=$2 rev=$3 mirror=$4
	if [ -d "$path/.git" ] && git -C "$path" rev-parse -q --verify HEAD > /dev/null; then
		local head
		head=$(git -C "$path" rev-parse HEAD)
		if [ "$head" = "$rev" ] || { [ "$path" = src/soc ] && [ "$(git -C "$path" rev-parse HEAD^)" = "$rev" ]; }; then
			echo "$path: present ($head)"
			return
		fi
		# 禁止在已有本地改动的旧准备树上直接叠加新补丁集。
		if [ -n "$(git -C "$path" status --porcelain)" ]; then
			echo "fetch: $path at $head has local changes. Move it aside before fetching $rev." >&2
			exit 1
		fi
	fi
	mkdir -p "$path"
	git -C "$path" init -q
	git -C "$path" remote add origin "$url" 2> /dev/null || true
	if [ -z "$mirror" ]; then
		git -C "$path" fetch -q --depth 1 --no-tags origin "$rev"
	elif ! timeout 90 git -C "$path" fetch -q --depth 1 --no-tags origin "$rev"; then
		echo "$path: $url did not answer, from $mirror"
		git -C "$path" fetch -q --depth 1 --no-tags "$mirror" "$rev"
	fi
	git -C "$path" -c advice.detachedHead=false checkout -q FETCH_HEAD
	[ "$(git -C "$path" rev-parse HEAD)" = "$rev" ] || { echo "$path: got $(git -C "$path" rev-parse HEAD), not $rev"; exit 1; }
	echo "$path: $(git -C "$path" rev-parse --short HEAD)"
}

# OnePlus 13 原厂 6.6 vendor 内核（PJZ110 16.0.9，分支 oneplus/sm8750_b_16.0.0_oneplus_13）：
# 提供设备加载但 SM8850 SoC 仓库和模块包均缺失的驱动（风扇、LED 与相机稳压芯片、DCVS/SCMI 辅助、
# 其他平台时钟等）及其头文件。仅稀疏检出下列目录（完整仓库约 2 GB）。
MSM8750_DIRS="include drivers/soc/qcom/dcvs drivers/leds/fan drivers/leds/aw210xx
	drivers/regulator/camera_aw37004 drivers/thermal/qcom drivers/clk/qcom drivers/pinctrl/qcom
	drivers/interconnect/qcom drivers/phy/qualcomm drivers/firmware/arm_scmi drivers/clk/clk.h kernel/sched/walt"
fetch_sparse() {
	local path=$1 url=$2 rev=$3
	if [ -d "$path/.git" ] && git -C "$path" rev-parse -q --verify HEAD > /dev/null; then
		echo "$path: present ($(git -C "$path" rev-parse --short HEAD))"
		return
	fi
	mkdir -p "$path"
	git -C "$path" init -q
	git -C "$path" remote add origin "$url" 2> /dev/null || true
	git -C "$path" sparse-checkout set --no-cone $(for d in $MSM8750_DIRS; do echo "/$d"; done)
	git -C "$path" fetch -q --depth 1 --no-tags --filter=blob:none origin "$rev"
	git -C "$path" -c advice.detachedHead=false checkout -q FETCH_HEAD
	echo "$path: $(git -C "$path" rev-parse --short HEAD) (sparse)"
}

# 即使本地已有检出，每次拉取仍重新解析分支引用。
# 保留完整提交历史与 tag，供 Kbuild 计算版本号与版本名。
fetch_versioned_repo() {
	local path=$1 url=$2 rev=$3
	if [ ! -d "$path/.git" ]; then
		git init -q "$path"
		git -C "$path" remote add origin "$url"
	elif [ "$(git -C "$path" remote get-url origin)" != "$url" ]; then
		echo "$path: unexpected origin, expected $url" >&2
		exit 1
	fi
	git -C "$path" fetch -q --tags --filter=blob:none origin "$rev"
	git -C "$path" checkout -q --detach FETCH_HEAD
	echo "$path: $(git -C "$path" rev-parse HEAD) ($(git -C "$path" describe --tags --always))"
}

variant=${OP13_KSU_LKM:-none}
if [ "$1" = --lkm-only ]; then
	variant=${2:-all}
fi
case "$variant" in
	none|all|kowsu|kernelsu|bakasu) ;;
	*) echo "fetch: unknown LKM variant '$variant'" >&2; exit 1 ;;
esac

mkdir -p src
pids=()
resolved=(src/nomount)
# NoMount 通过提交数计算版本号，需保留完整历史与 tag。
fetch_versioned_repo src/nomount https://github.com/maxsteeel/nomount.git 950d2ca6193d26fcd460e39397c31758e04d06ae &
pids+=($!)
inputs=("${GKI_INPUTS[@]}")
if [ "$1" != --lkm-only ]; then
	inputs+=("${INPUTS[@]}")
	resolved+=(src/msm8750)
	fetch_sparse src/msm8750 https://github.com/OnePlusOSS/android_kernel_oneplus_sm8750.git \
		6028f47faddaa27700f8dd3a1d83906ea8f27170 &
	pids+=($!)
fi
if [ "$variant" = all ] || [ "$variant" = kowsu ]; then
	resolved+=(src/KernelSU)
	fetch_versioned_repo src/KernelSU https://github.com/KOWX712/KernelSU.git "${KOWSU_REV:-HEAD}" &
	pids+=($!)
fi
if [ "$variant" = all ] || [ "$variant" = kernelsu ]; then
	resolved+=(src/KernelSU-Official)
	fetch_versioned_repo src/KernelSU-Official https://github.com/tiann/KernelSU.git "${KSU_OFFICIAL_REV:-HEAD}" &
	pids+=($!)
fi
if [ "$variant" = all ] || [ "$variant" = bakasu ]; then
	resolved+=(src/BakaSU)
	fetch_versioned_repo src/BakaSU https://github.com/Baka-SU/BakaSU.git "${BAKASU_REV:-HEAD}" &
	pids+=($!)
fi
for item in "${inputs[@]}"; do
	IFS='|' read -r path url rev mirror <<< "$item"
	fetch "$path" "$url" "$rev" "$mirror" &
	pids+=($!)
done
failed=0
for p in "${pids[@]}"; do wait "$p" || failed=1; done
[ "$failed" = 0 ] || exit 1
# 仅记录本次构建实际使用的源码输入，即使缓存中存在其他变体。
{
	for item in "${inputs[@]}"; do
		IFS='|' read -r path url rev mirror <<< "$item"
		printf '%s\t%s\n' "$path" "$rev"
	done
	for path in "${resolved[@]}"; do
		printf '%s\t%s\n' "$path" "$(git -C "$path" rev-parse HEAD)"
	done
} > src/pins.lock
if [ "$1" = --lkm-only ]; then exit 0; fi

# 应用参考移植的 6.18 SoC 集成补丁（含 6.12 -> 6.18 适配及 kalama 相关改动，sun 平台不使用 kalama）
SOC=src/soc
want=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["target_tree"])' ref_8550/provenance/soc-baseline.json)
if [ "$(git -C $SOC log -1 --format=%s)" != "Apply reference 6.18 SoC integration" ]; then
	git -C $SOC apply --index --whitespace=nowarn "$ROOT/ref_8550/patches/soc-sm8550.patch"
	[ "$(git -C $SOC write-tree)" = "$want" ] || { echo "fetch: SoC tree differs from the reference"; exit 1; }
	git -C $SOC -c user.name=op13-port -c user.email=op13-port@localhost commit -q -m "Apply reference 6.18 SoC integration"
fi
echo "src/soc: reference integration $(git -C $SOC rev-parse --short HEAD) (tree $want)"

# SoC 仓库的 include/ 按 OnePlus 目录布局包含指向 OnePlus 代码树的软链接（vendor/oplus 位于内核旁，
# 如 include/linux/sa_common.h -> ../../../../vendor/oplus/kernel/cpu/sched/...），共 28 处
# （调度器、帧率加速、HybridSwap、mm、设备信息等）：此处将其指向 OnePlus 6.12 开源包中的 vendor/oplus
mkdir -p vendor && ln -sfn ../src/mods8850/vendor/oplus vendor/oplus
echo "vendor/oplus -> $(readlink vendor/oplus): $(find src/soc -xtype l | wc -l) SoC repo links still dangling"
