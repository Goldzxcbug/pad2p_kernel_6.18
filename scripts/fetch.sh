#!/bin/bash
# fetch.sh: every source input at a pinned revision (shallow), into src/ and ref_8550/. Idempotent.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

# Every input follows its latest commit, resolved when the build starts (resolve below; the commits a
# build used are in src/pins.lock, which the workflow keeps with the logs). Ported from
# walunt236/op13_kernel_6.18 (opt/pins.py, opt/pins.conf). How each one follows:
#   commit:<id>          that commit, pinned: the kernel itself (every upstream merge brings hundreds
#                        of changes; it moves only when its pin does)
#   branch:<name>        the branch's latest commit
#   tag:<pattern>        the highest version among the matching tags
#   ref8550:<file>:<key> the commit the reference port (ref_8550, resolved first) records in its
#                        provenance: its 6.18 fixes are written against that tree (src/soc must come
#                        out as exactly the tree it records), so these follow it, not their branches
# path | url | how [| mirror: the same repository elsewhere, tried when url does not answer]
REF_INPUT="ref_8550|https://github.com/JiaqiLi404/android_kernel_618_for_sm8550.git|branch:main"
INPUTS=(
	# ACK android17-6.18-lts, pinned: "Merge 6.18.70 into android17-6.18-lts" (before: 6.18.68, 32ad3c73f569;
	# 6.18.67, 3a182c7628ca; 6.18.65, c22205f6c5bc; android17-6.18 at 6.18.32, ff4a6c3bb0f4)
	"src/common|https://android.googlesource.com/kernel/common|commit:8591b9b10dc02509971fa67932853ada7342e29a"
	"src/soc|https://github.com/OnePlusOSS/android_kernel_oneplus_sm8850.git|ref8550:provenance/soc-baseline.json:upstream_revision"
	"src/mods8850|https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850.git|ref8550:provenance/upstreams.json:qualcomm-modules"
	"src/mods8750|https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750.git|branch:oneplus/sm8750_b_16.0.0_oneplus_13"
	"src/mkbootimg|https://android.googlesource.com/platform/system/tools/mkbootimg|branch:main-kernel-build-2024"
	# HMBird II, OnePlus' sched_ext scheduler driver (GPL-2.0): OnePlus' own release of it (the OnePlus
	# 15's oplus_bsp_sched_ext, OnePlusOSS) ported to 6.18 and ColorOS 17 by Shaosu, with its two GKI
	# patches (tools/prep_common.sh) and its WALT / sched_assist fixes (scripts/walt_fix.py,
	# scripts/oplus_fix.py). Kernel side only: the scheduler itself is OnePlus' user-space plugin
	# (libhmbirdm.so), which is not part of this kernel and not distributed with it
	"src/hmbird|https://github.com/JlANBA/op13_hmbird_II_6.18.git|branch:main"
	# fgetpriority (aerath-stuff/fgetpriority, GPL-2.0), built in (tools/prep_common.sh: drivers/fgetpriority):
	# apps can no longer probe other apps' UIDs with getpriority/setpriority/ioprio_get/ioprio_set
	"src/fgetpriority|https://github.com/aerath-stuff/fgetpriority.git|branch:master"
	# AnyKernel3 (osm0sis): the flashable zip (scripts/build_ak3.sh). master's scripts, and the arm64-tools
	# branch's tools (magiskboot, busybox, ...: master's are 32-bit ARM)
	"src/AnyKernel3|https://github.com/osm0sis/AnyKernel3.git|branch:master"
	"src/AnyKernel3-arm64|https://github.com/osm0sis/AnyKernel3.git|branch:arm64-tools"
	# Qualcomm's touch-drivers techpack, which OnePlus' release leaves out (qts, st_fts, focaltech_fts,
	# Qualcomm's goodix_ts and atmel_mxt_ts): the latest SM8750 release tag. CodeLinaro was unreachable
	# for hours once (2026-12-10): then the tags of a GitHub repository that merged touch-drivers with
	# its history, and failing that its commit of LA.VENDOR.15.4.0.r1-21700-pakala.QSSI16.0
	"src/touch-drivers|https://git.codelinaro.org/clo/la/platform/vendor/opensource/touch-drivers.git|tag:LA.VENDOR.15.4.0.r1-*-pakala.QSSI*|https://github.com/Crisp-los/android_kernel_xiaomi_sm8750-modules.git"
)
TOUCH_FALLBACK=f76c4b66c30efea9b43a604143bbbec6b75089c4
LOCK=$ROOT/src/pins.lock
mkdir -p src && : > "$LOCK"

# resolve <url> <how> [mirror]: the commit to fetch (empty when nothing answers)
resolve() {
	local url=$1 how=$2 mirror=$3 kind=${2%%:*} arg=${2#*:} u sha
	case $kind in
	commit)
		sha=$arg ;;
	branch)
		for u in "$url" $mirror; do
			sha=$(timeout 90 git ls-remote "$u" "refs/heads/$arg" 2> /dev/null | cut -f1)
			[ -n "$sha" ] && break
		done ;;
	tag)
		for u in "$url" $mirror; do
			sha=$(timeout 90 git ls-remote --tags "$u" "refs/tags/$arg" 2> /dev/null | python3 -I -c '
import re, sys
c = {}
for line in sys.stdin:
	sha, ref = line.split()
	name = ref[len("refs/tags/"):]
	if name.endswith("^{}"):
		c[name[:-3]] = sha	# an annotated tag: the commit it points to
	else:
		c.setdefault(name, sha)
key = lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)]
print(c[max(c, key=key)] if c else "")')
			[ -n "$sha" ] && break
		done ;;
	ref8550)
		sha=$(python3 -I - "$ROOT/ref_8550/${arg%%:*}" "${arg#*:}" <<'PY2'
import json, sys
d = json.load(open(sys.argv[1]))
k = sys.argv[2]
if isinstance(d, dict) and isinstance(d.get(k), str):
	print(d[k])
else:
	items = d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), [])
	print(next((i.get("revision", "") for i in items if isinstance(i, dict) and i.get("component") == k), ""))
PY2
) ;;
	esac
	echo "$sha"
}

fetch() {
	local path=$1 url=$2 rev=$3 mirror=$4
	# (src/soc: the reference's integration is committed on top of it)
	if git -C "$path" merge-base --is-ancestor "$rev" HEAD 2> /dev/null; then
		echo "$path: present ($(git -C "$path" rev-parse --short HEAD))"
		return
	fi
	rm -rf "$path"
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

# pin <path> <url> <how> [mirror]: resolve, record in src/pins.lock, print the commit; stops when nothing
# answers (touch-drivers: its last known release commit then)
pin() {
	local sha
	sha=$(resolve "$2" "$3" "$4")
	if [ -z "$sha" ] && [ "$1" = src/touch-drivers ]; then
		sha=$TOUCH_FALLBACK
		echo "fetch: $1: no tag resolved, its last known release ($sha)" >&2
	fi
	[ -n "$sha" ] || { echo "fetch: $1: $3 did not resolve ($2)" >&2; exit 1; }
	printf '%s\t%s\t%s\n' "$1" "$3" "$sha" >> "$LOCK"
	echo "$sha"
}

# the reference port first: src/soc and src/mods8850 follow its provenance
IFS='|' read -r path url how mirror <<< "$REF_INPUT"
rev=$(pin "$path" "$url" "$how")
fetch "$path" "$url" "$rev" ""

# the OnePlus 13's own 6.6 vendor kernel (PJZ110 16.0.9, branch oneplus/sm8750_b_16.0.0_oneplus_13):
# drivers the phone loads that neither the SM8850 SoC repo nor the modules release has (fan, LED and
# camera regulator chips, the DCVS/SCMI helpers, the other chipsets' clocks ...), and its headers.
# Only those directories (sparse; the whole tree is 2 GB).
MSM8750_DIRS="include drivers/soc/qcom/dcvs drivers/leds/fan drivers/leds/aw210xx
	drivers/regulator/camera_aw37004 drivers/thermal/qcom drivers/clk/qcom drivers/pinctrl/qcom
	drivers/interconnect/qcom drivers/phy/qualcomm drivers/firmware/arm_scmi drivers/clk/clk.h kernel/sched/walt"
fetch_sparse() {
	local path=$1 url=$2 rev=$3
	if [ "$(git -C "$path" rev-parse -q --verify HEAD 2> /dev/null)" = "$rev" ]; then
		echo "$path: present ($(git -C "$path" rev-parse --short HEAD))"
		return
	fi
	rm -rf "$path"
	mkdir -p "$path"
	git -C "$path" init -q
	git -C "$path" remote add origin "$url" 2> /dev/null || true
	git -C "$path" sparse-checkout set --no-cone $(for d in $MSM8750_DIRS; do echo "/$d"; done)
	git -C "$path" fetch -q --depth 1 --no-tags --filter=blob:none origin "$rev"
	git -C "$path" -c advice.detachedHead=false checkout -q FETCH_HEAD
	echo "$path: $(git -C "$path" rev-parse --short HEAD) (sparse)"
}
MSM_URL=https://github.com/OnePlusOSS/android_kernel_oneplus_sm8750.git
MSM_REV=$(pin src/msm8750 "$MSM_URL" branch:oneplus/sm8750_b_16.0.0_oneplus_13)
fetch_sparse src/msm8750 "$MSM_URL" "$MSM_REV" &
msm_pid=$!

# KernelSU: the official one (tiann/KernelSU), built into the kernel (tools/prep_common.sh), at main's
# latest: the manager's CI builds follow main too. Its whole history and tags (blobless): its Kbuild
# makes the version code the manager checks from `git rev-list --count HEAD`, the name from
# `git describe --tags`.
KSU_URL=https://github.com/tiann/KernelSU.git
KSU_REV=$(pin src/KernelSU-LKM "$KSU_URL" branch:main)
fetch_ksu() {
	local path=src/KernelSU-LKM
	if [ "$(git -C "$path" rev-parse -q --verify HEAD 2> /dev/null)" = "$KSU_REV" ]; then
		echo "$path: present ($(git -C "$path" rev-parse --short HEAD))"
		return
	fi
	if [ ! -d "$path/.git" ]; then
		git clone -q --filter=blob:none --no-checkout "$KSU_URL" "$path"
	else
		git -C "$path" fetch -q --tags --filter=blob:none origin
	fi
	git -C "$path" fetch -q --filter=blob:none origin "$KSU_REV" 2> /dev/null || true
	git -C "$path" -c advice.detachedHead=false checkout -q "$KSU_REV"
	echo "$path: $(git -C "$path" rev-parse --short HEAD) ($(git -C "$path" describe --tags))"
}
fetch_ksu &
ksu_pid=$!

# NoMount (maxsteeel/nomount): KernelSU modules' files redirected in the VFS instead of mounted, built
# in (tools/prep_common.sh: fs/nomount), at master's latest (its fixes land there before a release
# tag). Its whole history (blobless): its Makefile reports `git rev-list --count HEAD` as the version.
NOMOUNT_URL=https://github.com/maxsteeel/nomount.git
NOMOUNT_REV=$(pin src/nomount "$NOMOUNT_URL" branch:master)
fetch_nomount() {
	local path=src/nomount
	if [ "$(git -C "$path" rev-parse -q --verify HEAD 2> /dev/null)" = "$NOMOUNT_REV" ]; then
		echo "$path: present ($(git -C "$path" rev-parse --short HEAD))"
		return
	fi
	if [ ! -d "$path/.git" ]; then
		git clone -q --filter=blob:none --no-checkout "$NOMOUNT_URL" "$path"
	else
		git -C "$path" fetch -q --tags --filter=blob:none origin
	fi
	git -C "$path" fetch -q --filter=blob:none origin "$NOMOUNT_REV" 2> /dev/null || true
	git -C "$path" -c advice.detachedHead=false checkout -q "$NOMOUNT_REV"
	echo "$path: $(git -C "$path" rev-parse --short HEAD) ($(git -C "$path" describe --tags))"
}
fetch_nomount &
nomount_pid=$!

pids=()
for item in "${INPUTS[@]}"; do
	IFS='|' read -r path url how mirror <<< "$item"
	rev=$(pin "$path" "$url" "$how" "$mirror")
	fetch "$path" "$url" "$rev" "$mirror" &
	pids+=($!)
done
for p in "${pids[@]}" "$msm_pid" "$ksu_pid" "$nomount_pid"; do wait "$p"; done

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
