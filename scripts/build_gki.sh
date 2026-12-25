#!/bin/bash
# build_gki.sh: ACK 6.18 with the port's edits and config -> out/gki (Image, in-tree modules), and
# the in-tree modules installed (stripped) under out/gki-staging.
set -e
. "$(dirname "$0")/env.sh"
GKI_ABI=${OP13_GKI_ABI:-0}
HMBIRD=${OP13_HMBIRD:-1}
MEMCG_V2=${OP13_MEMCG_V2:-$GKI_ABI}
if [ "$GKI_ABI" = 1 ]; then
	if [ "$MEMCG_V2" != 1 ]; then
		echo "build_gki: OP13_GKI_ABI=1 requires OP13_MEMCG_V2=1 (Google GKI 6.18 has CONFIG_MEMCG_V1=n)" >&2
		exit 1
	fi
	if [ "$HMBIRD" != 1 ]; then
		echo "build_gki: OP13_GKI_ABI=1 requires OP13_HMBIRD=1 (Google GKI 6.18 has CONFIG_SCHED_CLASS_EXT=y)" >&2
		exit 1
	fi
fi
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
if [ "$HMBIRD" = 1 ]; then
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
if [ "$MEMCG_V2" = 1 ]; then
	grep -q '^# CONFIG_MEMCG_V1 is not set' "$O/.config" \
		|| { echo "build_gki: OP13_MEMCG_V2=1 but CONFIG_MEMCG_V1 is still enabled"; exit 1; }
	for cfg in CONFIG_MEMCG CONFIG_BLK_CGROUP_IOCOST CONFIG_OP13_MEMCG_V2; do
		grep -q "^${cfg}=y" "$O/.config" \
			|| { echo "build_gki: OP13_MEMCG_V2=1 but ${cfg} is not enabled"; exit 1; }
	done
	awk '$3 == "op13_memcg_v2_on_policy_load" { found = 1 } END { exit !found }' "$O/System.map" \
		|| { echo "build_gki: OP13_MEMCG_V2=1 but vmlinux lacks op13_memcg_v2_on_policy_load"; exit 1; }
	grep -aFq "SELinux: k618 applied memcg v2 compatibility rules" "$O/arch/arm64/boot/Image" \
		|| { echo "build_gki: OP13_MEMCG_V2=1 but Image lacks memcg v2 SELinux rules"; exit 1; }
else
	for cfg in CONFIG_MEMCG_V1 CONFIG_BLK_CGROUP_IOCOST; do
		grep -q "^${cfg}=y" "$O/.config" \
			|| { echo "build_gki: OP13_MEMCG_V2=0 but ${cfg} is not enabled"; exit 1; }
	done
	if awk '$3 == "op13_memcg_v2_on_policy_load" { found = 1 } END { exit !found }' "$O/System.map"; then
		echo "build_gki: OP13_MEMCG_V2=0 but vmlinux still contains op13_memcg_v2_on_policy_load"
		exit 1
	fi
	if grep -aFq "SELinux: k618 applied memcg v2 compatibility rules" "$O/arch/arm64/boot/Image"; then
		echo "build_gki: OP13_MEMCG_V2=0 but Image still contains memcg v2 SELinux rules"
		exit 1
	fi
fi
if [ "$GKI_ABI" = 1 ]; then
	for cfg in CONFIG_SHADOW_CALL_STACK CONFIG_HARDENED_USERCOPY CONFIG_FORTIFY_SOURCE \
		CONFIG_LIST_HARDENED CONFIG_UBSAN CONFIG_PREEMPT CONFIG_SCHED_PROXY_EXEC; do
		grep -q "^${cfg}=y" "$O/.config" \
			|| { echo "build_gki: OP13_GKI_ABI=1 but ${cfg} is not enabled"; exit 1; }
	done
fi
rm -rf "$ROOT/out/gki-staging"
"${KMAKE[@]}" INSTALL_MOD_PATH="$ROOT/out/gki-staging" INSTALL_MOD_STRIP=1 modules_install > /dev/null
# the build/ and source/ links lead back into the tree (the artifact upload would follow them)
rm -f "$ROOT"/out/gki-staging/lib/modules/*/build "$ROOT"/out/gki-staging/lib/modules/*/source
rel=$(cat "$O/include/config/kernel.release")
if [ -n "${OP13_KNAME:-}" ]; then
	case "$rel" in
	6.18.[0-9]*"$OP13_KNAME")
		suffix="${rel#6.18.}"
		patchlevel="${suffix%"$OP13_KNAME"}"
		case "$patchlevel" in
		''|*[!0-9]*) echo "build_gki: kernel release is $rel"; exit 1 ;;
		esac
		;;
	*) echo "build_gki: kernel release is $rel"; exit 1 ;;
	esac
elif [ "$GKI_ABI" = 1 ]; then
	grep -qE '^6\.18\.[0-9]+-android17-[0-9]+-Gold_bug$' "$O/include/config/kernel.release" \
		|| { echo "build_gki: kernel release is $rel"; exit 1; }
else
	grep -qE '^6\.18\.[0-9]+-Gold_bug$' "$O/include/config/kernel.release" \
		|| { echo "build_gki: kernel release is $rel"; exit 1; }
fi
echo "build_gki: built in $(( $(date +%s) - start )) s: $(cat "$O/include/config/kernel.release"), \
$(find "$ROOT/out/gki-staging" -name '*.ko' | wc -l) modules, $(grep -c ' warning: ' "$ROOT/out/gki-build.log") warnings"
