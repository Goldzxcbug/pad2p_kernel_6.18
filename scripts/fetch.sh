#!/bin/bash
# Fetch pinned kernel/driver inputs and the latest KernelSU sources.
# --lkm-only [all|kowsu|kernelsu|bakasu] skips the vendor and boot image sources.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

# path | url | revision [| mirror: the same commit elsewhere, tried when url does not answer]
INPUTS=(
	# ACK android17-6.18-lts (6.18.67; before: 6.18.65, c22205f6c5bc; android17-6.18 at 6.18.32, ff4a6c3bb0f4)
	"src/common|https://android.googlesource.com/kernel/common|3a182c7628ca5d85d08438b5772e0033a5a6b35a"
	"ref_8550|https://github.com/JiaqiLi404/android_kernel_618_for_sm8550.git|c3956156ce7c4193c451dfda531fad72d35bfebb"
	"src/soc|https://github.com/OnePlusOSS/android_kernel_oneplus_sm8850.git|fc30e54174d254ff7f33622a9278e4435f6718d2"
	"src/mods8850|https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850.git|5ab2a689ff87d7d28c511f1762cf41c1b90d965a"
	"src/mods8750|https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750.git|d50b305f7da9e14715a25120a4ac7b1a4b8b97c3"
	"src/mkbootimg|https://android.googlesource.com/platform/system/tools/mkbootimg|f5c284e8998dd8a085cf027bb518b6c2b84cf744"
	# Qualcomm's touch-drivers techpack, which OnePlus' release leaves out (qts, st_fts, focaltech_fts,
	# Qualcomm's goodix_ts and atmel_mxt_ts): tag LA.VENDOR.15.4.0.r1-21700-pakala.QSSI16.0 (SM8750).
# CodeLinaro was unreachable for hours (2026-12-10): the same commit is in a GitHub repository that
# merged touch-drivers with its history (a commit id names its content, so it is the same tree)
	"src/touch-drivers|https://git.codelinaro.org/clo/la/platform/vendor/opensource/touch-drivers.git|f76c4b66c30efea9b43a604143bbbec6b75089c4|https://github.com/Crisp-los/android_kernel_xiaomi_sm8750-modules.git"
)

fetch() {
	local path=$1 url=$2 rev=$3 mirror=$4
	if [ -d "$path/.git" ] && git -C "$path" rev-parse -q --verify HEAD > /dev/null; then
		echo "$path: present ($(git -C "$path" rev-parse --short HEAD))"
		return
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

# the OnePlus 13's own 6.6 vendor kernel (PJZ110 16.0.9, branch oneplus/sm8750_b_16.0.0_oneplus_13):
# drivers the phone loads that neither the SM8850 SoC repo nor the modules release has (fan, LED and
# camera regulator chips, the DCVS/SCMI helpers, the other chipsets' clocks ...), and its headers.
# Only those directories (sparse; the whole tree is 2 GB).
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

# Resolve the upstream default branch on every fetch, even for existing checkouts.
# Keep full history and tags for Kbuild's version code and name.
fetch_ksu_repo() {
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

variant=all
if [ "$1" = --lkm-only ]; then
	variant=${2:-all}
	case "$variant" in
		all|kowsu|kernelsu|bakasu) ;;
		*) echo "fetch: unknown LKM variant '$variant'" >&2; exit 1 ;;
	esac
fi

pids=()
if [ "$1" != --lkm-only ]; then
	fetch_sparse src/msm8750 https://github.com/OnePlusOSS/android_kernel_oneplus_sm8750.git \
		6028f47faddaa27700f8dd3a1d83906ea8f27170 &
	pids+=($!)
fi
if [ "$variant" = all ] || [ "$variant" = kowsu ]; then
	fetch_ksu_repo src/KernelSU https://github.com/KOWX712/KernelSU.git "${KOWSU_REV:-HEAD}" &
	pids+=($!)
fi
if [ "$variant" = all ] || [ "$variant" = kernelsu ]; then
	fetch_ksu_repo src/KernelSU-Official https://github.com/tiann/KernelSU.git "${KSU_OFFICIAL_REV:-HEAD}" &
	pids+=($!)
fi
if [ "$variant" = all ] || [ "$variant" = bakasu ]; then
	fetch_ksu_repo src/BakaSU https://github.com/Baka-SU/BakaSU.git "${BAKASU_REV:-HEAD}" &
	pids+=($!)
fi
for item in "${INPUTS[@]}"; do
	IFS='|' read -r path url rev mirror <<< "$item"
	if [ "$1" = --lkm-only ] && [ "$path" != src/common ] && [ "$path" != ref_8550 ]; then
		continue
	fi
	fetch "$path" "$url" "$rev" "$mirror" &
	pids+=($!)
done
for p in "${pids[@]}"; do wait "$p"; done
if [ "$1" = --lkm-only ]; then exit 0; fi

# the reference's 6.18 SoC integration (6.12 -> 6.18 fixes, plus kalama, which sun does not use)
SOC=src/soc
want=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["target_tree"])' ref_8550/provenance/soc-baseline.json)
if [ "$(git -C $SOC log -1 --format=%s)" != "Apply reference 6.18 SoC integration" ]; then
	git -C $SOC apply --index --whitespace=nowarn "$ROOT/ref_8550/patches/soc-sm8550.patch"
	[ "$(git -C $SOC write-tree)" = "$want" ] || { echo "fetch: SoC tree differs from the reference"; exit 1; }
	git -C $SOC -c user.name=op13-port -c user.email=op13-port@localhost commit -q -m "Apply reference 6.18 SoC integration"
fi
echo "src/soc: reference integration $(git -C $SOC rev-parse --short HEAD) (tree $want)"

# The SoC repo's include/ has links into OnePlus' tree by OnePlus' layout (vendor/oplus beside the
# kernel: include/linux/sa_common.h -> ../../../../vendor/oplus/kernel/cpu/sched/...), 28 of them
# (scheduler, frame boost, hybridswap, mm, device info): vendor/oplus here, OnePlus' 6.12 release's
# -- the SoC repo's own
mkdir -p vendor && ln -sfn ../src/mods8850/vendor/oplus vendor/oplus
echo "vendor/oplus -> $(readlink vendor/oplus): $(find src/soc -xtype l | wc -l) SoC repo links still dangling"
