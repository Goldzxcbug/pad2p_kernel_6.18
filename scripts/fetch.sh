#!/bin/bash
# Fetch pinned kernel/driver inputs and the latest KernelSU sources.
# --lkm-only [all|kowsu|kernelsu|bakasu] skips the vendor and boot image sources.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

# path | url | revision [| mirror: the same commit elsewhere, tried when url does not answer]
HMBIRD=${OP13_HMBIRD:-1}
GKI_INPUTS=(
	"src/fgetpriority|https://github.com/aerath-stuff/fgetpriority.git|a02e9b38495a9e6fddc6452e6ea7fc273e871c67"
	# ACK android17-6.18-lts (6.18.70, test-99; before: 6.18.68, 32ad3c73f569)
	"src/common|https://android.googlesource.com/kernel/common|8591b9b10dc02509971fa67932853ada7342e29a"
	"ref_8550|https://github.com/JiaqiLi404/android_kernel_618_for_sm8550.git|c3956156ce7c4193c451dfda531fad72d35bfebb"
)
if [ "$HMBIRD" = 1 ]; then
	GKI_INPUTS=(
		"src/hmbird|https://github.com/JlANBA/op13_hmbird_II_6.18.git|32a0b0273db9384a32d97da8629c2b2e2e248566"
		"${GKI_INPUTS[@]}"
	)
fi
INPUTS=(
	# AnyKernel3 master scripts and the separate 64-bit tool binaries.
	"src/AnyKernel3|https://github.com/osm0sis/AnyKernel3.git|41f04bdb4ee30a44e429c2c1131d5e8bb32b15f1"
	"src/AnyKernel3-arm64|https://github.com/osm0sis/AnyKernel3.git|cc7d2cee9b1b4298f6ab8666eb4486dea342748c"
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
		local head
		head=$(git -C "$path" rev-parse HEAD)
		if [ "$head" = "$rev" ] || { [ "$path" = src/soc ] && [ "$(git -C "$path" rev-parse HEAD^)" = "$rev" ]; }; then
			echo "$path: present ($head)"
			return
		fi
		# Never apply a new patch set on top of an old prepared tree.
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

# Resolve branch inputs on each fetch, even for existing checkouts.
# Keep full history and tags for Kbuild's version code and name.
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

variant=all
if [ "$1" = --lkm-only ]; then
	variant=${2:-all}
	case "$variant" in
		all|kowsu|kernelsu|bakasu) ;;
		*) echo "fetch: unknown LKM variant '$variant'" >&2; exit 1 ;;
	esac
fi

mkdir -p src
pids=()
resolved=(src/nomount)
# NoMount computes its version using the commit count. Keep its history and tags.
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
# Record only this build's inputs, even when other variants are cached.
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
