#!/bin/bash
# build_gki.sh: 构建 ACK 6.18 GKI 内核（android17-6.18-kg6 ABI + memcg v2）-> out/gki 与 out/gki-staging。
set -e
. "$(dirname "$0")/env.sh"

bash "$ROOT/tools/prep_common.sh"
bash "$ROOT/tools/config_gki.sh" "$C" "$O"
start=$(date +%s)
# 同时生成树外 KernelSU 模块所需的 SELinux 头文件。
{ "${KMAKE[@]}" "${AFDO[@]}" -j"$J" Image modules && "${KMAKE[@]}" "${AFDO[@]}" -j"$J" security/selinux/built-in.a; } > "$ROOT/out/gki-build.log" 2>&1 \
	|| { tail -40 "$ROOT/out/gki-build.log"; exit 1; }

# 校验 Google GKI 6.18 ABI、memcg v2 及 sched_ext 核心契约。
for cfg in CONFIG_SHADOW_CALL_STACK CONFIG_HARDENED_USERCOPY CONFIG_FORTIFY_SOURCE \
	CONFIG_LIST_HARDENED CONFIG_UBSAN CONFIG_PREEMPT CONFIG_SCHED_PROXY_EXEC \
	CONFIG_SCHED_CLASS_EXT CONFIG_EXT_GROUP_SCHED CONFIG_MEMCG \
	CONFIG_BLK_CGROUP_IOCOST CONFIG_OP13_MEMCG_V2; do
	grep -q "^${cfg}=y" "$O/.config" \
		|| { echo "build_gki: ${cfg} is not enabled"; exit 1; }
done
grep -q '^# CONFIG_MEMCG_V1 is not set' "$O/.config" \
	|| { echo "build_gki: CONFIG_MEMCG_V1 must be disabled"; exit 1; }
if [ "$OP13_STRICT_GKI" = 1 ]; then
	for cfg in CONFIG_IOSCHED_BFQ CONFIG_BLK_ICQ CONFIG_BLK_WBT CONFIG_DAMON \
		CONFIG_RCU_LAZY_DEFAULT_OFF CONFIG_MODULE_SIG_SHA1 CONFIG_ARM_ARCH_TIMER_OOL_WORKAROUND \
		CONFIG_HWMON CONFIG_NVME_HWMON CONFIG_THERMAL_HWMON; do
		grep -q "^${cfg}=y" "$O/.config" \
			|| { echo "build_gki: strict GKI requires ${cfg}=y"; exit 1; }
	done
	for cfg in CONFIG_CORESIGHT CONFIG_CORESIGHT_SOURCE_ETM4X CONFIG_CORESIGHT_TRBE CONFIG_CORESIGHT_LINKS_AND_SINKS; do
		grep -q "^${cfg}=m" "$O/.config" \
			|| { echo "build_gki: strict GKI requires ${cfg}=m"; exit 1; }
	done
	for cfg in CONFIG_BPF_STREAM_PARSER CONFIG_TLS; do
		! grep -qE "^${cfg}=[ym]" "$O/.config" \
			|| { echo "build_gki: strict GKI requires ${cfg} disabled"; exit 1; }
	done
	python3 -I "$ROOT/tools/check_gki_abi.py" --check-stg --strict --symvers "$O/Module.symvers" --vmlinux-target "$O/vmlinux"
	if [ "$OP13_BBR3" = 1 ]; then
		python3 -I "$ROOT/tools/test_bbr3.py"
	fi
fi
awk '$3 == "op13_memcg_v2_on_policy_load" { found = 1 } END { exit !found }' "$O/System.map" \
	|| { echo "build_gki: vmlinux lacks op13_memcg_v2_on_policy_load"; exit 1; }
grep -aFq "SELinux: k618 applied memcg v2 compatibility rules" "$O/arch/arm64/boot/Image" \
	|| { echo "build_gki: Image lacks memcg v2 SELinux rules"; exit 1; }

# HMBird II 的 hook/kfunc 别名/SELinux 规则与 CONFIG_SCHED_CLASS_EXT（GKI ABI）解耦。
if [ "$OP13_HMBIRD" = 1 ]; then
	for symbol in ext_sched_class scx_bpf_dispatch scx_bpf_consume; do
		awk -v s="$symbol" '$3 == s { found = 1 } END { exit !found }' "$O/System.map" \
			|| { echo "build_gki: OP13_HMBIRD=1 but vmlinux lacks $symbol"; exit 1; }
	done
	grep -aFq "SELinux: k618 applied HMBird II compatibility rules" "$O/arch/arm64/boot/Image" \
		|| { echo "build_gki: OP13_HMBIRD=1 but Image lacks HMBird SELinux rules"; exit 1; }
else
	for symbol in scx_bpf_dispatch scx_bpf_consume; do
		if awk -v s="$symbol" '$3 == s { found = 1 } END { exit !found }' "$O/System.map"; then
			echo "build_gki: OP13_HMBIRD=0 but vmlinux still contains HMBird kfunc alias $symbol"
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
else
	grep -qE '^6\.18\.[0-9]+-android17-6\.18-kg[0-9]+-Gold_Bug$' "$O/include/config/kernel.release" \
		|| { echo "build_gki: kernel release is $rel"; exit 1; }
fi

echo "build_gki: built in $(( $(date +%s) - start )) s: $rel, \
$(find "$ROOT/out/gki-staging" -name '*.ko' | wc -l) modules, $(grep -c ' warning: ' "$ROOT/out/gki-build.log") warnings"
