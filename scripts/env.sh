# env.sh: 构建脚本共用的路径与工具链配置（通过 source 引入）。
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
C=$ROOT/src/common		# ACK 6.18 内核源码
O=$ROOT/out/gki			# GKI 内核构建输出目录
S=$ROOT/src/soc			# Qualcomm/OnePlus SoC 模块源码（sm8850 代码树，按 sun 平台构建）
REF=$ROOT/ref_8550/kernel-6.18	# 参考移植仓库的辅助脚本
J=${JOBS:-$(nproc)}

# 集中管理的构建开关（主线始终采用 Google GKI 6.18 ABI + memcg v2）。
# 保留 OP13_PERF 作为旧总开关的向后兼容默认值；各项改进均可独立控制。
OP13_HMBIRD=${OP13_HMBIRD:-0}
OP13_STRICT_GKI=${OP13_STRICT_GKI:-1}
OP13_MEMCOMP=${OP13_MEMCOMP:-0}
OP13_LOGGER=${OP13_LOGGER:-0}
_OP13_PERF_DEF=${OP13_PERF:-1}
OP13_BBR3=${OP13_BBR3:-$_OP13_PERF_DEF}
OP13_ADIOS=${OP13_ADIOS:-$_OP13_PERF_DEF}
OP13_AUTOFDO=${OP13_AUTOFDO:-$_OP13_PERF_DEF}
OP13_BACKPORTS=${OP13_BACKPORTS:-$_OP13_PERF_DEF}
OP13_PERF=${OP13_PERF:-$([ "$OP13_BBR3$OP13_ADIOS$OP13_AUTOFDO$OP13_BACKPORTS" != "0000" ] && echo 1 || echo 0)}
export OP13_HMBIRD OP13_STRICT_GKI OP13_MEMCOMP OP13_LOGGER OP13_BBR3 OP13_ADIOS OP13_AUTOFDO OP13_BACKPORTS OP13_PERF
if [ "$OP13_STRICT_GKI" = 1 ] && [ "$OP13_MEMCOMP" = 1 ]; then
	echo "env.sh: OP13_STRICT_GKI=1 cannot be combined with OP13_MEMCOMP=1" >&2
	return 1 2>/dev/null || exit 1
fi

# 统一排序规则（与 CI 的 C.UTF-8 一致）：模块与符号列表会通过 sort 和 comm 比较，
# 若宿主机 locale 的排序规则不同，可能导致名称被静默漏掉而无报错（walunt236/op13_kernel_6.18, 2ee7f34）
export LC_ALL=C.UTF-8

# 编译器选择顺序：Google clang-r584948c (22.0.1) 或 toolchain/ 下的本地 LLVM 22，
# 其次是 apt.llvm.org 的 LLVM 22（CI 安装路径），最后回退到 PATH 中的 clang
for CLANG_DIR in "$ROOT/toolchain/clang-r584948c/bin" "$ROOT/toolchain/llvm-22.1.8/bin" /usr/lib/llvm-22/bin; do
	if [ -x "$CLANG_DIR/clang" ]; then
		PATH=$CLANG_DIR:$PATH
		if [ -z "${LIBCLANG_PATH:-}" ] && [ -d "${CLANG_DIR%/bin}/lib" ]; then
			export LIBCLANG_PATH="${CLANG_DIR%/bin}/lib"
		fi
		break
	fi
done
# 可选的本地 CI 对齐宿主机工具（pahole 1.30、bindgen 0.72.1）与固定版本的 Rust 1.91.1
for TOOL_DIR in "$ROOT/toolchain/host-tools/bin" "$ROOT/toolchain/rust-1.91.1/bin"; do
	[ -d "$TOOL_DIR" ] && PATH=$TOOL_DIR:$PATH
done
# 仅在 clang 前启用 ccache（以 `clang` 放入 PATH 前端，ccache 会自动查找其后的真实编译器）
if [ "${USE_CCACHE:-1}" = 1 ] && command -v ccache > /dev/null; then
	mkdir -p "$ROOT/toolchain/ccache-bin"
	ln -sfn "$(command -v ccache)" "$ROOT/toolchain/ccache-bin/clang"
	PATH=$ROOT/toolchain/ccache-bin:$PATH
	export CCACHE_DIR=${CCACHE_DIR:-$ROOT/.ccache}
	export CCACHE_COMPRESS=${CCACHE_COMPRESS:-1}
	export CCACHE_MAXSIZE=${CCACHE_MAXSIZE:-15G}
	export CCACHE_BASEDIR=$ROOT CCACHE_NOHASHDIR=1 CCACHE_SLOPPINESS=time_macros,include_file_mtime,include_file_ctime
fi
export PATH
export KBUILD_BUILD_HOST=build-host KBUILD_BUILD_USER=build-user KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP="Sat Nov 21 00:00:00 UTC 2026"
# LOCALVERSION=（显式置空）：内核版本号严格为 6.18.<n> + CONFIG_LOCALVERSION，不附加其他后缀
# KCPPFLAGS：Android 官方构建传给内核及所有 vendor 模块的统一宏定义（Kleaf 的 COMMON_KCFLAGS、
# SoC 仓库的 build.config.common）：vendor 代码据此选择 Android 分支路径（如 qcacld 的 IOMMU 配置、
# cnss 等；必须用 KCPPFLAGS 而非 KCFLAGS，因为后续脚本会覆写 KCFLAGS）
# KBUILD_GENDWARFKSYMS_STABLE=1：启用 gendwarfksyms --stable 模式，使 ANDROID_KABI_USE /
# ANDROID_KABI_IGNORE 规则在计算 KMI 符号 CRC 时生效，维持与 Google 官方预编译模块的一致性。
KMAKE=(make -C "$C" O="$O" ARCH=arm64 LLVM=1 LLVM_IAS=1 LOCALVERSION= KBUILD_GENDWARFKSYMS_STABLE=1 KCPPFLAGS=-D__ANDROID_COMMON_KERNEL__)
# 编译器优化使用的 AutoFDO 采样配置（perf/kernel.afdo，OP13_AUTOFDO=1；参见 tools/perf_tune.py）：
# 仅用于内核主构建及其重链接阶段（build_gki.sh、build_bootimg.sh）——未采样到的函数会被视为冷路径，
# 因此树外模块不启用 AutoFDO。重链接时也必须传入，否则所有目标文件会被无 AutoFDO 地重新编译
AFDO=()
if [ "${OP13_AUTOFDO:-1}" = 1 ]; then
	if [ "${OP13_AFDO:-}" = "none" ]; then
		:
	elif [ -n "${OP13_AFDO:-}" ]; then
		AFDO=(CLANG_AUTOFDO_PROFILE="$OP13_AFDO")
	else
		AFDO=(CLANG_AUTOFDO_PROFILE="$ROOT/perf/kernel.afdo")
	fi
fi

# mods_drop：按模块名输出需要排除的模块列表（device/op13/mods-drop.txt；
# 启用 memcomp 即 OP13_MEMCOMP=1 时额外包含 perf/memcomp/mods-drop.txt）
mods_drop() {
	local f=("$ROOT/device/op13/mods-drop.txt")
	[ "${OP13_MEMCOMP:-0}" = 1 ] && f+=("$ROOT/perf/memcomp/mods-drop.txt")
	# OPD2413 使用 peach_v2；显式设为空字符串可构建所有变体。
	printf '%s ' "${OP13_SKIP_WLAN_VARIANTS-qca_cld3_kiwi_v2 qca_cld3_peach}"
	# 关闭 HMBird II（OP13_HMBIRD=0）时排除 oplus_bsp_sched_ext，确保既不构建也不打包
	# HMBird II 或 OnePlus 13 的 /proc/hmbird_sched 占位模块。
	[ "${OP13_HMBIRD:-0}" = 1 ] || printf '%s ' oplus_bsp_sched_ext
	# OP13_STRICT_GKI=1 时关闭 CONFIG_TLS（维持 netns_mib=112B），从原厂期望列表中排除 tls；
	# 同时从 device/op13/mods-drop.txt 中恢复 5 个提供官方 KMI 符号（共 72 项）的 GKI 模块
	# （can_dev/can/6lowpan/ieee802154/mac802154，与原厂 system_dlkm.load 一致），
	# 使最终镜像本身同样满足 10,113/10,113 全量 abi.stg KMI 符号。
	if [ "${OP13_STRICT_GKI:-1}" = 1 ]; then
		printf '%s ' tls
		cat "${f[@]}" | grep -vE '^[[:space:]]*(#|$)' \
			| grep -vxE 'can_dev|can|6lowpan|ieee802154|mac802154' | tr '\n' ' '
	else
		cat "${f[@]}" | grep -vE '^[[:space:]]*(#|$)' | tr '\n' ' '
	fi
}

# oplus_features_config OUT：根据当前构建开关过滤 device/op13/oplus-features.config。
oplus_features_config() {
	if [ "${OP13_HMBIRD:-0}" = 1 ]; then
		cp "$ROOT/device/op13/oplus-features.config" "$1"
	else
		grep -vE '^CONFIG_OPLUS_FEATURE_SCHED_EXT=' "$ROOT/device/op13/oplus-features.config" > "$1"
	fi
}

# soc_autoconf OUT：生成供 SoC 代码树之外的模块使用的 vendor 配置头文件——基于 SoC 构建评估出的
# 选项（src/soc/gen/autoconf_vendor.h，内核自身的 autoconf.h 不含这些选项），剔除其他芯片平台选项
# 及 KGSL 自带的 governor（由 KGSL 自行构建）。所有依赖 SoC 头文件的树外构建都必须强制 -include 此文件，
# 否则头文件在选项未定义时会把函数退化为内联桩（如 smem.h 的 qcom_smem_get() 会直接返回 0x13，
# 导致 OnePlus 的 projectinfo 读取时崩溃，见 test-31）。
# 同时剔除 build_soc.sh 在 sun_perf 之外额外强制启用的选项（out/soc-forced-opts.txt）：这些选项仅用于
# 编译设备所需的 SoC 模块，树外模块仍应看到原始 sun_perf 配置（例如 tmecom 曾破坏 securemsm 链接，见 test-26）。
soc_autoconf() {
	local forced=" "
	[ -f "$ROOT/out/soc-forced-opts.txt" ] && forced=" $(cut -d= -f1 "$ROOT/out/soc-forced-opts.txt" | tr '\n' ' ')"
	awk -v forced="$forced" '
	     /^#ifndef CONFIG_/ { o = $2; sub(/_MODULE$/, "", o); if (index(forced, " " o " ")) { skip = 3 } }
	     /^#ifndef CONFIG_ARCH_/ && $2 != "CONFIG_ARCH_SUN" { skip = 3 }
	     /^#ifndef CONFIG_DEVFREQ_GOV_QCOM_(ADRENO_TZ|GPUBW_MON)(_MODULE)?$/ { skip = 3 }
	     skip { skip--; next } { print }' "$S/gen/autoconf_vendor.h" > "$1"
	grep -q 'CONFIG_ARCH_SUN' "$1" || { echo "soc_autoconf: CONFIG_ARCH_SUN is not in the SoC configuration"; return 1; }
	# 附加 OnePlus 自身模块的功能开关（device/op13/oplus-features.config）：SoC 仓库的 sun 配置来自
	# Qualcomm 且不含这些宏，需补齐以保持 OnePlus 代码按原厂方式编译。
	# 当以 `soc_autoconf OUT techpacks` 调用时，剔除会反调 OnePlus 模块（构建在 techpacks 之后）的开关：
	# 例如 MM_OSVELTE 会让 KGSL 注册到 mm_osvelte 内存跟踪器（register_mtrack_debugger），导致 msm_kgsl
	# 在 modpost 阶段失败并拖垮整包构建（run 45427714881）。GPU 不应依赖可能未构建的内存统计模块。
	local drop=" "
	[ "$2" = techpacks ] && drop="$drop CONFIG_OPLUS_FEATURE_MM_OSVELTE "
	[ "${OP13_HMBIRD:-0}" = 1 ] || drop="$drop CONFIG_OPLUS_FEATURE_SCHED_EXT "
	awk -F= -v drop="$drop" '/^CONFIG_/ && !index(drop, " " $1 " ") { n = $1; if ($2 == "m") n = n "_MODULE"; printf "#ifndef %s\n#define %s 1\n#endif\n", n, n }' \
		"$ROOT/device/op13/oplus-features.config" >> "$1"
}

# oplus_overlay DIR TREE：在 DIR 中重建 SoC 仓库指向 OnePlus 代码树的头文件软链接
# （如 include/soc/oplus/boot、include/linux/sched_assist.h -> ../vendor/oplus/...），只要 TREE
# （某 vendor/oplus 目录）存在对应文件且 DIR 尚未占用该路径就指向 TREE。SoC 仓库源自 OnePlus 15，
# 若不覆盖，OnePlus 13 模块会优先读到 OnePlus 15 的 oplus_project.h、sched_assist.h 等头文件
# （导致 projectinfo 报 undeclared identifier 'PRE_EVB1' 及 get_project 相关模块异常）。
# 编译时 DIR 会置于 SoC include 目录之前。
oplus_overlay() {
	local d=$1 t=$2 l rel
	(cd "$S" && find include -type l -lname '*vendor/oplus/*') | while read -r l; do
		rel=$(readlink "$S/$l"); rel=${rel#*vendor/oplus/}
		[ -e "$t/$rel" ] || continue
		[ -e "$d/${l#include/}" ] && continue
		mkdir -p "$d/$(dirname "${l#include/}")"
		ln -sfn "$t/$rel" "$d/${l#include/}"
	done
	# SoC 仓库中直接存放了旧副本而非软链接的头文件（含 _data_ocdt.h 同目录引用的 oplus_midplat.h）：
	# 其旧版 oplus_project.h/_data_ocdt.h 缺少 FACTORY_MODE（OnePlus 无线手写笔依赖），且 PCB_VERSION
	# 枚举值与 TREE 中 kernel/boot/include 编译出的 projectinfo 模块不一致；
	# 另外补齐 OnePlus 自有内核树存在而 SoC 仓库缺失的链接（如 geas 所需的 <linux/geas_ctrl.h>）。
	for l in soc/oplus/system/oplus_project.h:kernel/boot/include/oplus_project.h \
		soc/oplus/system/oplus_project_data_ocdt.h:kernel/boot/include/oplus_project_data_ocdt.h \
		soc/oplus/system/oplus_midplat.h:kernel/boot/include/oplus_midplat.h \
		linux/geas_ctrl.h:kernel/cpu/game_opt/geas_ctrl.h; do
		[ -e "$t/${l#*:}" ] && [ ! -e "$d/${l%%:*}" ] || continue
		mkdir -p "$d/$(dirname "${l%%:*}")"
		ln -sfn "$t/${l#*:}" "$d/${l%%:*}"
	done
}

# Strict GKI leaves the core, ETM4x, TRBE, funnel and replicator to ACK.
SUN_TRACE_MODULES=(coresight-{tmc,stm,cti,tpdm,tpda,trace-noc,dummy,tgu,csr,remote-etm,tmc-sec,qmi,uetm})
