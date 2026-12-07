#!/bin/bash
# build_ksu_lkm.sh: build KowSU (KOWX712/KernelSU) as an out-of-tree LKM (kernelsu.ko) against our
# exact 6.18 GKI build (matching vermagic, MODVERSIONS CRCs, and SHA-256 module signing key).
# The kernel Image itself stays pure (no built-in KSU); patch init_boot.img with out/ksu-lkm/kernelsu.ko.
set -e
. "$(dirname "$0")/env.sh"

KSU_SRC=$ROOT/src/KernelSU/kernel
OUT=$ROOT/out/ksu-lkm
LOG=$ROOT/out/ksu-lkm-build.log
# Match the KowSU manager package installed on OPD2413 (com.kowx712.supermanager, sig 0x375 / 484fcba6...).
KSU_PKG=${KSU_PACKAGE_NAME:-com.kowx712.supermanager}
[ -f "$O/Module.symvers" ] || { echo "build_ksu_lkm: build the kernel first (scripts/build_gki.sh)"; exit 1; }
[ -f "$KSU_SRC/Kbuild" ] || { echo "build_ksu_lkm: $KSU_SRC missing (scripts/fetch.sh)"; exit 1; }

rm -rf "$OUT" && mkdir -p "$OUT/build/preinit" "$OUT/staging"
start=$(date +%s)
{
	# Install UAPI headers into $O/usr/include so KernelSU's preinit runner builds
	"${KMAKE[@]}" -j"$J" headers_install
	"${KMAKE[@]}" M="$KSU_SRC" MO="$OUT/build" CONFIG_KSU=m KSU_PACKAGE_NAME="$KSU_PKG" -j"$J" modules
	"${KMAKE[@]}" M="$KSU_SRC" MO="$OUT/build" CONFIG_KSU=m KSU_PACKAGE_NAME="$KSU_PKG" \
		INSTALL_MOD_PATH="$OUT/staging" INSTALL_MOD_STRIP=1 modules_install
} > "$LOG" 2>&1 || {
	grep -E ': (fatal )?error: |\*\*\* |ERROR:' "$LOG" | head -30 || tail -30 "$LOG"
	echo "build_ksu_lkm: FAILED after $(( $(date +%s) - start )) s"
	exit 1
}

KO=$(find "$OUT/staging" -name kernelsu.ko | head -1)
[ -f "$KO" ] || { echo "build_ksu_lkm: kernelsu.ko missing after modules_install"; exit 1; }
cp "$KO" "$OUT/kernelsu.ko"
REL=$(cat "$O/include/config/kernel.release")
VM=$(modinfo -F vermagic "$OUT/kernelsu.ko" 2>/dev/null || true)
echo "build_ksu_lkm: built in $(( $(date +%s) - start )) s -> $OUT/kernelsu.ko ($(du -h "$OUT/kernelsu.ko" | cut -f1), vermagic: $VM)"
echo "$VM" | grep -qF "$REL" || { echo "build_ksu_lkm: vermagic mismatch (expected $REL)"; exit 1; }
