#!/bin/bash
# build_ksu_lkm.sh: build KowSU (KOWX712/KernelSU) as an out-of-tree LKM (kernelsu.ko) against our
# exact 6.18 GKI configuration (matching struct layouts, CFI, and vermagic).
# The kernel Image itself stays pure (no built-in KSU); patch init_boot.img with out/ksu-lkm/kernelsu.ko.
set -e
. "$(dirname "$0")/env.sh"

KSU_SRC=$ROOT/src/KernelSU/kernel
OUT=$ROOT/out/ksu-lkm
LOG=$ROOT/out/ksu-lkm-build.log
# Match the KowSU manager package installed on OPD2413 (com.kowx712.supermanager, sig 0x375 / 484fcba6...).
KSU_PKG=${KSU_PACKAGE_NAME:-com.kowx712.supermanager}
[ -f "$O/.config" ] || { echo "build_ksu_lkm: configure the kernel first (tools/config_gki.sh)"; exit 1; }
[ -f "$KSU_SRC/Kbuild" ] || { echo "build_ksu_lkm: $KSU_SRC missing (scripts/fetch.sh)"; exit 1; }

# KowSU LKM intentionally references unexported kernel symbols (resolved dynamically at load time by
# ksuinit via kallsyms). Temporarily apply KowSU's official ddk-lkm.yml modpost patch so Kbuild skips
# export checks and emits a valid empty __version_ext_names string, then restore modpost.c on exit.
MODPOST=$C/scripts/mod/modpost.c
MODPOST_BAK=$OUT/modpost.c.bak
rm -rf "$OUT" && mkdir -p "$OUT/build/preinit"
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

start=$(date +%s)
{
	# Rebuild patched modpost and generated headers (works both standalone and after full build_gki.sh)
	"${KMAKE[@]}" -j"$J" modules_prepare
	[ -f "$O/security/selinux/flask.h" ] || "${KMAKE[@]}" -j"$J" security/selinux/built-in.a
	# Install UAPI headers into $O/usr/include so KernelSU's preinit runner builds
	"${KMAKE[@]}" -j"$J" headers_install
	"${KMAKE[@]}" M="$KSU_SRC" MO="$OUT/build" CONFIG_KSU=m KSU_PACKAGE_NAME="$KSU_PKG" -j"$J" modules
} > "$LOG" 2>&1 || {
	grep -E ': (fatal )?error: |\*\*\* |ERROR:' "$LOG" | head -30 || tail -30 "$LOG"
	echo "build_ksu_lkm: FAILED after $(( $(date +%s) - start )) s"
	exit 1
}

KO=$OUT/build/kernelsu.ko
[ -f "$KO" ] || { echo "build_ksu_lkm: kernelsu.ko missing after build"; exit 1; }
cp "$KO" "$OUT/kernelsu.ko"
llvm-strip -d "$OUT/kernelsu.ko"
REL=$(cat "$O/include/config/kernel.release")
VM=$(modinfo -F vermagic "$OUT/kernelsu.ko" 2>/dev/null || true)
echo "build_ksu_lkm: built in $(( $(date +%s) - start )) s -> $OUT/kernelsu.ko ($(du -h "$OUT/kernelsu.ko" | cut -f1), vermagic: $VM)"
echo "$VM" | grep -qF "$REL" || { echo "build_ksu_lkm: vermagic mismatch (expected $REL)"; exit 1; }
