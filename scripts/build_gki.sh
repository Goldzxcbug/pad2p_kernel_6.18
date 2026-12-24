#!/bin/bash
# build_gki.sh: ACK 6.18 with the port's edits and config -> out/gki (Image, in-tree modules), and
# the in-tree modules installed (stripped) under out/gki-staging.
set -e
. "$(dirname "$0")/env.sh"
bash "$ROOT/tools/prep_common.sh"
bash "$ROOT/tools/config_gki.sh" "$C" "$O"
start=$(date +%s)
# Prepare the SELinux headers also used by the external KernelSU modules.
{ "${KMAKE[@]}" "${AFDO[@]}" -j"$J" security/selinux/ && "${KMAKE[@]}" "${AFDO[@]}" -j"$J" Image modules; } > "$ROOT/out/gki-build.log" 2>&1 || {
	grep -m 30 -E '^ERROR: modpost:|: (fatal )?error: |\*\*\* ' "$ROOT/out/gki-build.log" \
		|| tail -30 "$ROOT/out/gki-build.log"
	echo "build_gki: FAILED after $(( $(date +%s) - start )) s"
	exit 1
}
test -s "$O/arch/arm64/boot/Image"
test -s "$O/drivers/android/binder/rust_binder.ko"
for symbol in init_ipc_ns put_ipc_ns; do
	awk -v symbol="$symbol" '$2 == symbol && $3 == "vmlinux" && $4 == "EXPORT_SYMBOL" { print; found = 1 }
		END { exit !found }' "$O/Module.symvers" \
		|| { echo "build_gki: missing vmlinux export for $symbol"; exit 1; }
done
if [ "${OP13_HMBIRD:-1}" = 1 ]; then
	grep -q '^CONFIG_SCHED_CLASS_EXT=y' "$O/.config" \
		|| { echo "build_gki: OP13_HMBIRD=1 but CONFIG_SCHED_CLASS_EXT is not enabled"; exit 1; }
	for symbol in ext_sched_class scx_bpf_dispatch scx_bpf_consume; do
		awk -v s="$symbol" '$3 == s { found = 1 } END { exit !found }' "$O/System.map" \
			|| { echo "build_gki: OP13_HMBIRD=1 but vmlinux lacks $symbol"; exit 1; }
	done
	grep -aFq "SELinux: k618 applied HMBird II compatibility rules" "$O/arch/arm64/boot/Image" \
		|| { echo "build_gki: OP13_HMBIRD=1 but Image lacks HMBird SELinux rules"; exit 1; }
else
	! grep -q '^CONFIG_SCHED_CLASS_EXT=y' "$O/.config" \
		|| { echo "build_gki: OP13_HMBIRD=0 but CONFIG_SCHED_CLASS_EXT is still enabled"; exit 1; }
	for symbol in ext_sched_class scx_bpf_dispatch scx_bpf_consume; do
		if awk -v s="$symbol" '$3 == s { found = 1 } END { exit !found }' "$O/System.map"; then
			echo "build_gki: OP13_HMBIRD=0 but vmlinux still contains $symbol"
			exit 1
		fi
	done
	for marker in "SELinux: k618 applied HMBird II compatibility rules" "oplus_hmbird_proc"; do
		if grep -aFq "$marker" "$O/arch/arm64/boot/Image"; then
			echo "build_gki: OP13_HMBIRD=0 but Image still contains HMBird marker: $marker"
			exit 1
		fi
	done
fi
rm -rf "$ROOT/out/gki-staging"
"${KMAKE[@]}" INSTALL_MOD_PATH="$ROOT/out/gki-staging" INSTALL_MOD_STRIP=1 modules_install > /dev/null
# the build/ and source/ links lead back into the tree (the artifact upload would follow them)
rm -f "$ROOT"/out/gki-staging/lib/modules/*/build "$ROOT"/out/gki-staging/lib/modules/*/source
grep -qE '^6\.18\.[0-9]+-Gold_bug$' "$O/include/config/kernel.release" \
	|| { echo "build_gki: kernel release is $(cat "$O/include/config/kernel.release")"; exit 1; }
echo "build_gki: built in $(( $(date +%s) - start )) s: $(cat "$O/include/config/kernel.release"), \
$(find "$ROOT/out/gki-staging" -name '*.ko' | wc -l) modules, $(grep -c ' warning: ' "$ROOT/out/gki-build.log") warnings"
