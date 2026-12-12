#!/bin/bash
# build_ksu_lkm.sh: build out-of-tree KernelSU LKMs against our exact 6.18 GKI configuration
# (matching struct layouts, CFI, and vermagic).
# The kernel Image itself stays pure (no built-in KSU); patch init_boot.img with the chosen .ko.
#
# Usage: bash scripts/build_ksu_lkm.sh [all | kowsu | kernelsu | bakasu]...
#   Default (no args): all (builds KowSU, Official KernelSU, and BakaSU LKMs).
set -e
. "$(dirname "$0")/env.sh"

OUT=$ROOT/out/ksu-lkm
[ -f "$O/.config" ] || { echo "build_ksu_lkm: configure the kernel first (tools/config_gki.sh)"; exit 1; }

# Resolve requested variants (CLI args > KSU_VARIANTS env > all)
REQUESTED=("$@")
if [ "${#REQUESTED[@]}" -eq 0 ]; then
	if [ -n "${KSU_VARIANTS:-}" ]; then
		read -r -a REQUESTED <<< "$KSU_VARIANTS"
	else
		REQUESTED=(all)
	fi
fi

VARIANTS=()
add_variant() {
	local v=$1 existing
	for existing in "${VARIANTS[@]}"; do
		[ "$existing" = "$v" ] && return
	done
	VARIANTS+=("$v")
}
for arg in "${REQUESTED[@]}"; do
	case "$arg" in
		all)
			add_variant kowsu
			add_variant kernelsu
			add_variant bakasu
			;;
		kowsu)
			add_variant kowsu
			;;
		kernelsu|official)
			add_variant kernelsu
			;;
		bakasu)
			add_variant bakasu
			;;
		*)
			echo "build_ksu_lkm: unknown variant '$arg' (expected: all, kowsu, kernelsu, bakasu)"
			exit 1
			;;
	esac
done

variant_src() {
	case "$1" in
		kowsu)    echo "$ROOT/src/KernelSU/kernel" ;;
		kernelsu) echo "$ROOT/src/KernelSU-Official/kernel" ;;
		bakasu)   echo "$ROOT/src/BakaSU/kernel" ;;
	esac
}

variant_out() {
	case "$1" in
		kowsu)    echo "$OUT/android17-6.18_kernelsu-kowsu.ko" ;;
		kernelsu) echo "$OUT/android17-6.18_kernelsu-official.ko" ;;
		bakasu)   echo "$OUT/android17-6.18_kernelsu-bakasu.ko" ;;
	esac
}

for v in "${VARIANTS[@]}"; do
	src_dir=$(variant_src "$v")
	[ -f "$src_dir/Kbuild" ] || { echo "build_ksu_lkm: $src_dir missing for variant '$v' (scripts/fetch.sh)"; exit 1; }
done

# KernelSU LKMs intentionally reference unexported kernel symbols (resolved dynamically at load
# time by ksuinit via kallsyms). Temporarily patch modpost.c so Kbuild skips export checks and
# emits an empty __versions section (plus valid empty __version_ext_names on 6.18), then restore
# modpost.c on exit. This works both after full build_gki.sh and in standalone LKM-only builds.
MODPOST=$C/scripts/mod/modpost.c
MODPOST_BAK=$OUT/modpost.c.bak
mkdir -p "$OUT"
cp "$MODPOST" "$MODPOST_BAK"
restore_modpost() {
	if [ -f "$MODPOST_BAK" ]; then
		cp "$MODPOST_BAK" "$MODPOST"
		rm -f "$MODPOST_BAK"
		"${KMAKE[@]}" -j"$J" scripts/mod/modpost > /dev/null 2>&1 || true
	fi
}
trap restore_modpost EXIT

sed -i -E 's/^([[:space:]]*)check_exports\(mod\);/\1\/\/ check_exports(mod);/' "$MODPOST"
sed -i -E 's/^([[:space:]]*)s->module = exp->module;/\1\/\/ s->module = exp->module;/' "$MODPOST"
sed -i 's/^static void check_exports(/static void __attribute__((unused)) check_exports(/' "$MODPOST"
sed -i 's/__version_ext_names\\") =\\n/__version_ext_names\\") = \\"\\"\\n/' "$MODPOST"
grep -q '// check_exports(mod);' "$MODPOST" || { echo "build_ksu_lkm: modpost patch failed"; exit 1; }

# One-time kernel preparation shared across all requested variants
PREP_LOG=$ROOT/out/ksu-lkm-prep.log
{
	"${KMAKE[@]}" -j"$J" modules_prepare
	[ -f "$O/security/selinux/flask.h" ] || "${KMAKE[@]}" -j"$J" security/selinux/built-in.a
	[ -f "$O/usr/include/linux/unistd.h" ] || "${KMAKE[@]}" -j"$J" headers_install INSTALL_HDR_PATH="$O/usr"
} > "$PREP_LOG" 2>&1 || {
	grep -E ': (fatal )?error: |\*\*\* |ERROR:' "$PREP_LOG" | head -30 || tail -30 "$PREP_LOG"
	echo "build_ksu_lkm: kernel prep FAILED"
	exit 1
}

REL=$(cat "$O/include/config/kernel.release")

verify_empty_versions() {
	python3 - "$1" <<'PY'
import struct, sys
data = open(sys.argv[1], "rb").read()
assert data[:4] == b"\x7fELF" and data[4] == 2, "not ELF64"
e_shoff = struct.unpack_from("<Q", data, 40)[0]
e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
for i in range(e_shnum):
    off = e_shoff + i * e_shentsize
    sh_name = struct.unpack_from("<I", data, off)[0]
    sh_size = struct.unpack_from("<Q", data, off + 32)[0]
    end = data.index(b"\0", shstr_off + sh_name)
    if data[shstr_off + sh_name:end] == b"__versions":
        if sh_size != 0:
            sys.exit(f"__versions size must be 0, got {sh_size}")
        sys.exit(0)
sys.exit("missing __versions section")
PY
}

build_variant() {
	local variant=$1
	local ksu_src out_ko build_dir log start ko vm rev extra_args=()

	ksu_src=$(variant_src "$variant")
	out_ko=$(variant_out "$variant")
	build_dir=$OUT/build-$variant
	log=$ROOT/out/ksu-lkm-$variant.log

	case "$variant" in
		kowsu)
			# Match KowSU manager package (com.kowx712.supermanager) by default
			extra_args=(CONFIG_KSU=m KSU_PACKAGE_NAME="${KSU_PACKAGE_NAME:-com.kowx712.supermanager}")
			;;
		kernelsu)
			# Official tiann/KernelSU (me.weishu.kernelsu + official signature defaults)
			extra_args=(CONFIG_KSU=m)
			;;
		bakasu)
			# BakaSU LKM (ddk_compatible.mk): tracepoint hook + multi-manager (BakaSU/KernelSU/KowSU)
			extra_args=(CONFIG_KSU=m CONFIG_KSU_TRACEPOINT_HOOK=y CONFIG_KSU_MULTI_MANAGER_SUPPORT=y)
			;;
	esac

	rm -rf "$build_dir"
	mkdir -p "$build_dir/preinit" "$build_dir/compat" "$build_dir/tools/code_generation/syscall_no"

	start=$(date +%s)
	"${KMAKE[@]}" M="$ksu_src" MO="$build_dir" "${extra_args[@]}" -j"$J" modules > "$log" 2>&1 || {
		grep -E ': (fatal )?error: |\*\*\* |ERROR:' "$log" | head -30 || tail -30 "$log"
		echo "build_ksu_lkm ($variant): FAILED after $(( $(date +%s) - start )) s"
		exit 1
	}

	ko=$build_dir/kernelsu.ko
	[ -f "$ko" ] || { echo "build_ksu_lkm ($variant): kernelsu.ko missing after build"; exit 1; }

	# When vmlinux is available (full build), run KernelSU's check_symbol against vmlinux;
	# otherwise verify at minimum that __versions is present and empty.
	if [ -f "$O/vmlinux" ] && [ -f "$ksu_src/tools/check_symbol.c" ]; then
		clang "$ksu_src/tools/check_symbol.c" -o "$build_dir/check_symbol"
		"$build_dir/check_symbol" "$ko" "$O/vmlinux"
	else
		verify_empty_versions "$ko"
	fi

	# Strip debug info only; keep unsigned so ksuinit can relocate ELF in memory
	llvm-strip --strip-debug -o "$out_ko" "$ko"
	vm=$(modinfo -F vermagic "$out_ko" 2>/dev/null || true)
	rev=$(git -C "$ksu_src/.." rev-parse HEAD)
	echo "build_ksu_lkm ($variant $rev): built in $(( $(date +%s) - start )) s -> $out_ko ($(du -h "$out_ko" | cut -f1), vermagic: $vm)"
	echo "$vm" | grep -qF "$REL" || { echo "build_ksu_lkm ($variant): vermagic mismatch (expected $REL)"; exit 1; }
	printf '%s %s %s\n' "${out_ko##*/}" "$rev" "$REL" >> "$OUT/ksu-revisions.txt"
}

: > "$OUT/ksu-revisions.txt"
for v in "${VARIANTS[@]}"; do
	build_variant "$v"
done
