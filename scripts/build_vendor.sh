#!/bin/bash
# build_vendor.sh: 按 OnePlus 自身 Bazel 定义自动构建原厂设备加载的全部 OnePlus 驱动，
# 而非手工维护列表。分为两轮（pass）：
#
#   pass 1  OnePlus 13 自有 6.6 代码树（src/mods8750）：OnePlus 模块、该树自带的 Qualcomm techpack、
#           Qualcomm touch-drivers techpack、NFC 芯片驱动，以及 OnePlus 13 原厂 vendor 内核的
#           驱动目录（src/msm8750，见 scripts/fetch.sh）
#   pass 2  pass 1 未能构建的模块，改从 OnePlus 15 的 6.12 代码树（src/mods8850）再次尝试：
#           同属 ColorOS 16 驱动，已由官方完成大部分 6.6 -> 6.12 内核适配（调度器 vendor hook、
#           块设备层、dma-fence 等）
#
# 每轮流程：
#  1. 将源码复制到 out/vendor/<pass>/tree；
#  2. scripts/bzl_eval.py 解析该树中的 BUILD.bazel/.bzl（以 Python 桩模拟 Bazel 内置函数运行 Starlark），
#     记录每个模块的源码、头文件目录、宏定义、copts、defconfig 及依赖模块；随后对副本执行 6.12 -> 6.18
#     批量迁移（k618_fix618.py、tp_fix.py）与本移植专属修复（oplus_fix.py、vendor_fix618.py）；
#  3. scripts/vendor_kbuild.py 为各模块生成 Kbuild.<module> 并规划构建顺序：按需构建目标模块及其
#     依赖，跳过已构建模块；
#  4. 逐个构建：make -k M=<package> MO=<obj>/<module> OPMOD=<module>（-k 保证日志记录所有编译失败的
#     文件，而非遇首个错误即停），以 GKI 内核、强制引入的 SoC 配置（env.sh）及前置所有模块的
#     Module.symvers 为基底；
#  5. 构建仅有普通 Makefile 的目标模块（scripts/vendor_mkplan.py）：每个目录按所需开关编译一次。
#
# 失败模块会连同依赖它的模块一并跳过；boot 镜像仍可继续打包。产物收集至 out/vendormods
# （模块名写入 out/vendormods.list 供 mklists.py 排在最后并后台探测），各模块日志位于 out/vendor-log，
# 汇总在 out/vendor-log/summary.txt，两轮均未构建出的模块记录于 out/vendor-log/failed.txt。
set -e
. "$(dirname "$0")/env.sh"
W=$ROOT/out/vendor
OUTM=$ROOT/out/vendormods
LOG=$ROOT/out/vendor-log
ST=$ROOT/device/op13/stock
[ -f "$S/Module.symvers" ] || { echo "build_vendor: build the SoC modules first"; exit 1; }
rm -rf "$W" "$OUTM" "$LOG" && mkdir -p "$W" "$OUTM" "$LOG"
# 为并发执行的模块构建创建统一的 make jobserver（fd 9，共 $J 个令牌）：大模块可动态利用全部空闲 CPU；
# 若每个模块仅用 -j1，大型模块（如 Wi-Fi）在其余模块完成后只能单文件串行编译（run 45427714881 耗时约 11 分钟）
mkfifo "$W/jobserver" && exec 9<>"$W/jobserver" && rm -f "$W/jobserver"
printf '%*s' "$J" '' | tr ' ' '+' >&9
JOBSERVER="-j --jobserver-auth=9,9"
CONF=$W/soc-autoconf.h
soc_autoconf "$CONF"
: > "$LOG/summary.txt"
: > "$W/sg-held.txt"	# 调度器模块组暂留列表（见下文）

# 前置构建已生成的模块（SoC、techpack、内核树内模块、OnePlus 启动与触控模块）不再重复构建
HAVE=$W/have
mkdir -p "$HAVE"
for f in $(find "$S" "$ROOT/out/gki-staging" "$ROOT/out/tpmods" "$ROOT/out/oplusmods" "$ROOT/out/extramods" -name '*.ko' 2>/dev/null); do
	: > "$HAVE/$(basename "$f")"
done
if [ "$OP13_STRICT_GKI" = 1 ]; then
	for m in "${SUN_TRACE_MODULES[@]}"; do
		[ -s "$ROOT/out/coresight/modules/$m.ko" ] && : > "$HAVE/$m.ko"
	done
fi
# 排除列表中的模块（device/op13/mods-drop.txt、env.sh 的 mods_drop）也标记为已拥有，
# 但 oplus_lock_torture 除外（其在二次重试中仍会构建，由 build_bootimg.sh 最终排除）
MODS_DROP=$(mods_drop)
for d in $MODS_DROP; do
	[ "$d" = oplus_lock_torture ] && continue
	: > "$HAVE/$d.ko"
done
echo "build_vendor: left out (device/op13/mods-drop.txt): $MODS_DROP" | tee -a "$LOG/summary.txt"
SYMS="$S/Module.symvers $(ls "$ROOT"/out/tp-log/*.symvers "$ROOT"/out/oplus/*/Module.symvers "$ROOT"/out/extra/*/Module.symvers 2>/dev/null | tr '\n' ' ')"
# OnePlus 13 vendor 内核的设备树绑定头文件（其他平台时钟等），置于所有头文件搜索路径末尾；
# 仅引入 dt-bindings，避免引入其 6.6 版本的 linux/ 头文件
mkdir -p "$W/inc8750"
[ -d "$ROOT/src/msm8750/include/dt-bindings" ] && ln -sfn "$ROOT/src/msm8750/include/dt-bindings" "$W/inc8750/dt-bindings"
ok=0; bad=0

# prepare <pass 目录> <模块源码树> [目标内核版本，默认 6.6]：准备源码副本、解析模块定义
# （<pass 目录>/modules.json）、应用兼容性修复，并构建 OnePlus 头文件包含目录
prepare() {
	local P=$1 SRC=$2 KV=${3:-6.6} T=$1/tree r d h p
	mkdir -p "$T/vendor/qcom/opensource" "$P/inc/soc/oplus" "$P/inc/linux"
	QREPOS=$(cd "$SRC/vendor/qcom/opensource" && ls -d -- */ | tr -d / | grep -v -- '-devicetree$' | tr '\n' ' ')
	cp -r --reflink=auto "$SRC/vendor/oplus" "$T/vendor/oplus"
	# 在将 Bazel 目录软链接展开为实体副本前先打充电驱动补丁。
	git -C "$ROOT" apply --directory="${T#"$ROOT"/}" "$ROOT/scripts/supervooc-dpdm.patch"
	git -C "$ROOT" apply --directory="${T#"$ROOT"/}" "$ROOT/scripts/supervooc-shutdown.patch"
	[ "${P##*/}" = op13 ] && git -C "$ROOT" apply --directory="${T#"$ROOT"/}" "$ROOT/scripts/bouncing-ds-sched.patch"
	# 将树内目录软链接替换为实际拷贝，以匹配 Bazel 沙箱行为：若保留软链接，"<dir>/../x" 会基于链接目标
	# 解析（如 charger/bazel/v2 -> ../v2 导致 v2 的 <../voocphy/...> 误找到旧 v1 voocphy 引发重复定义）
	find "$T/vendor/oplus" -type l -xtype d | while read -r l; do
		tgt=$(readlink -f "$l")
		case $tgt in "$T"/*) rm "$l" && cp -r --reflink=auto "$tgt" "$l" ;; esac
	done
	for d in st nxp; do [ -d "$SRC/vendor/$d" ] && cp -r --reflink=auto "$SRC/vendor/$d" "$T/vendor/"; done
	for r in $QREPOS; do cp -r --reflink=auto "$SRC/vendor/qcom/opensource/$r" "$T/vendor/qcom/opensource/"; done
	# 在修改副本之前先解析 Bazel 模块定义；宏定义取自对应源码树的 kernel_platform
	oplus_features_config "$W/oplus-features.config"
	STOCK_CONFIG=$ROOT/out/soc-kconfig/.config:$W/oplus-features.config \
	BZL_KVER=$KV BZL_MACROS=$SRC/kernel_platform/oplus/bazel python3 -I "$ROOT/scripts/bzl_eval.py" "$T" "$P/modules.json" \
		vendor/oplus $(for r in $QREPOS; do echo "vendor/qcom/opensource/$r"; done)
	# 先应用本移植修复，避免参考移植的通用批量替换误伤特定模式（如结构体表中的 hrtimer 回调）
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$T/vendor" > /dev/null
	# 利用全部 CPU 并行执行参考移植的批量 API 迁移（scripts/par_fix618.py，与单线程等价但避免每轮耗时约 4 分钟）
	python3 -I "$ROOT/scripts/par_fix618.py" "$REF" "$J" "$T"/vendor/* "$T"/msm8750 2>&1 \
		| grep -v 'k618_fix618: 0 files changed' || true
	for d in "$T"/vendor/* "$T"/msm8750; do
		[ -d "$d" ] && python3 -I "$ROOT/scripts/oplus_fix.py" "$d"
	done
	# 应用参考移植的 6.12 -> 6.18 techpack 修复（跳过其 Xiaomi 与 5.15 相关改动，同 build_tp.sh），
	# 以及本源码树遇到的 6.18 API 适配（scripts/vendor_fix618.py）
	python3 -I "$ROOT/scripts/tp_fix.py" "$REF" "$T/vendor/qcom/opensource"
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$T/vendor" "$T/msm8750"
	# trace 头文件按原树布局使用相对内核 include/trace 的路径（../../../vendor/...、../../kernel/oplus_cpu/...）：
	# 若对应 trace 文件就在当前目录，则改写为该头文件所在目录的绝对路径；否则保留原路径以便通过 -I 查找
	# （如 OnePlus 相机 cam_trace_custom.h 写 "." 以引用另一目录中的 Qualcomm cam_trace.h）
	grep -rlZ --include='*.h' --include='*.c' -E 'define[[:space:]]+[A-Z0-9_]*TRACE_INCLUDE_PATH[[:space:]]+\.' "$T" | while IFS= read -r -d '' h; do
		f=$(sed -n -E 's#^[[:space:]]*\#[[:space:]]*define[[:space:]]+TRACE_INCLUDE_FILE[[:space:]]+([^[:space:]]+).*#\1#p' "$h" | head -1)
		[ -n "$f" ] || f=$(basename "$h" .h)
		[ -e "$(dirname "$h")/$f.h" ] || continue
		# TRACE_INCLUDE_PATH 会经过 C 预处理器展开：路径中若包含 GNU C 预定义宏名（linux、unix 等，展开为 1），
		# 会导致找不到头文件（如 Wi-Fi 报 qdf/1/src/qdf_tracepoint_defs.h not found），因此通过无冲突短名软链接中转
		d=$(dirname "$h")
		if echo "/$d/" | grep -qE '/(linux|unix|arm|aarch64|i386)/'; then
			mkdir -p "$P/tracedirs"
			n=$(ls "$P/tracedirs" | wc -l)
			ln -sfn "$d" "$P/tracedirs/t$n"
			d=$P/tracedirs/t$n
		fi
		sed -i -E "s#(define[[:space:]]+[A-Z0-9_]*TRACE_INCLUDE_PATH[[:space:]]+)\.[^[:space:]]*#\1$d#" "$h"
	done
	# 生成充电驱动的 IC 配置表（对应 Bazel 规则 oplus_chg_ic_cfg），输出到头文件目标（oplus_chg_v2_ic_cfg_headers）位置
	local CHG=$T/vendor/oplus/kernel/charger/bazel
	if [ -f "$CHG/v2/scripts/ic_cfg_parse.py" ]; then
		for d in oplus_chg_ic_cfg oplus_chg_v2_ic_cfg; do
			mkdir -p "$CHG/$d"
			python3 "$CHG/v2/scripts/ic_cfg_parse.py" -hd "$CHG/$d/oplus_chg_ic_cfg.h" -s "$CHG/$d/oplus_chg_ic_cfg_str.h" \
				-df "$CHG/$d/oplus_chg_ic_auto_debug.h" "$CHG/v2/config/oplus_chg_ic.json" > "$P/charger-ic-cfg.log" 2>&1 \
				|| echo "build_vendor: the charger's IC tables were not made ($P/charger-ic-cfg.log)"
		done
	fi
	# 按 OnePlus 内核树 include/soc/oplus 与 include/linux 路径布置头文件软链接；
	# boot/include 整组映射（oplus_project.h 会引用同目录的 oplus_project_data_ocdt.h）
	local K=$T/vendor/oplus/kernel
	lnk() { [ -e "$2" ] && { mkdir -p "$P/inc/$(dirname "$1")"; ln -sfn "$2" "$P/inc/$1"; }; return 0; }
	for h in "$K"/boot/include/*.h; do
		for p in soc/oplus soc/oplus/boot soc/oplus/system; do lnk "$p/$(basename "$h")" "$h"; done
	done
	for h in olc.h kernel_fb.h; do
		for p in soc/oplus/dft soc/oplus/system; do lnk "$p/$h" "$K/dft/include/$h"; done
	done
	lnk soc/oplus/device_info.h "$K/device_info/device_info/bazel/device_info.h"
	lnk soc/oplus/touchpanel_event_notify.h "$K/touchpanel/touchpanel_notify/bazel/touchpanel_event_notify.h"
	lnk soc/oplus/fpga_notify.h "$K/device_info/oplus_fpga/fpga_notify/fpga_notify.h"
	lnk soc/oplus/magcvr_notify.h "$K/device_info/magnetic_cover/magtransfer/magcvr_notify.h"
	lnk soc/oplus/dfr/oplus_bsp_dfr_ubt.h "$K/dfr/include/oplus_bsp_dfr_ubt.h"
	lnk soc/oplus/dfr/theia_send_event.h "$K/dfr/include/theia_send_event.h"
	lnk soc/oplus/system/oplus_mm_kevent_fb.h "$K/multimedia/feedback/common/oplus_mm_kevent_fb.h"
	lnk soc/oplus/system/oplus_trace_sensor.h "$T/vendor/oplus/sensor/kernel/oplus_trace_sensor/oplus_trace_sensor.h"
	lnk linux/oplus_kevent.h "$K/secureguard/gki2.0/rootguard_new/oplus_kevent.h"
	lnk linux/pogo_common.h "$K/device_info/pogo_keyboard/pogo_common.h"
	lnk soc/oplus/oplus_trackpoint_report.h "$T/vendor/qcom/opensource/display-drivers/oplus/common/trackpoint/oplus_trackpoint_report.h"
	lnk st_uapi.h "$T/vendor/st/opensource/driver/include/uapi/linux/nfc/st_uapi.h"
	# 6.x 中 UFS trace 头文件已迁入 UFS 核心目录，此处按旧路径兼容映射
	lnk trace/events/ufs.h "$C/drivers/ufs/core/ufs_trace.h"
	lnk ufs_trace.h "$C/drivers/ufs/core/ufs_trace.h"
	lnk ufs_trace_types.h "$C/drivers/ufs/core/ufs_trace_types.h"
	lnk pinctrl-msm.h "$S/drivers/pinctrl/qcom/pinctrl-msm.h"
	lnk trace/events/ufs_trace_types.h "$C/drivers/ufs/core/ufs_trace_types.h"
	# zsmalloc 使用内核自身版本（GKI 的 zsmalloc.ko）：引入 6.18 头文件而非 SoC 仓库中优先匹配的
	# 6.12 副本（zs_map_object、三参 zs_malloc），供 HybridSwap zram 调用（见 scripts/oplus_fix.py）
	lnk linux/zsmalloc.h "$C/include/linux/zsmalloc.h"
	# 还原 OnePlus 内核树的 kernel/oplus_cpu 路径，使 "../kernel/oplus_cpu/..." 相对包含可正常解析
	mkdir -p "$P/kernel" && ln -sfn "$K/cpu" "$P/kernel/oplus_cpu"
	# 用本源码树覆写 SoC 仓库指向 OnePlus 目录的其余头文件软链接（见 env.sh）
	oplus_overlay "$P/inc" "$T/vendor/oplus"
}

# mk_loop <plan>：按计划逐目录构建纯 Makefile 模块（复用 build() 中的 P、T 变量）
mk_loop() {
	local dir opts names tag MO vars defs o rc n o1 MO1 ko
	while IFS='|' read -r dir opts names; do
		tag=$(basename "$P")-mk-$(echo "$dir" | tr '/' '_')
		MO=$P/obj/$tag
		mkdir -p "$MO"
		# 声明为 Qualcomm 平台（与 OnePlus 内核配置及 Bazel "qcom" 宏一致）：
		# Makefile 据此选择平台源码（例如无此宏时 cpufreq_bouncing 与 kernel_fb 会误选 MediaTek 实现）
		vars="CONFIG_OPLUS_SYSTEM_KERNEL_QCOM=y"; defs="-DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM=1"
		# OnePlus CPU 与调度模块按带 WALT 内核配置编译（CONFIG_SCHED_WALT=m，尽管 SoC 默认关闭）：
		# 启用 sched_assist 的 WALT 路径（qcom_rearrange_pipeline_preferred_cpus）与 task_overload 的
		# WALT 负载统计。原厂设备上这些模块仅依赖 WALT 头文件，由 WALT 反向链接它们。
		case $dir in vendor/oplus/kernel/cpu/*) defs="$defs -DCONFIG_SCHED_WALT_MODULE=1" ;; esac
		for o in $opts; do vars="$vars $o=m"; defs="$defs -D${o}_MODULE=1"; done
		# 解析目录内 Android Makefile 传给 Kbuild 的根目录变量（KBUILD_OPTIONS += X_ROOT=$(KERNEL_SRC)/$(M)[/..]），
		# 例如 NFC 的 Kbuild 会包含 $(NFC_ROOT)/config/gki_nfc.conf
		if [ -f "$T/$dir/Makefile" ]; then
			for o in $(sed -n -E 's#^[[:space:]]*KBUILD_OPTIONS[[:space:]]*\+?=[[:space:]]*([A-Za-z0-9_]+)=\$\(KERNEL_SRC\)/\$\(M\)(/[^[:space:]]*)?[[:space:]]*$#\1=\2#p' "$T/$dir/Makefile"); do
				vars="$vars ${o%%=*}=$T/$dir${o#*=}"
			done
		fi
		# 汇总前置已构建符号表，但剔除本次 make 自身即将编译的模块（避免同一符号被重复导出遭 modpost 拒绝）——
		# 仅剔除 obj-m 及命中本次开关或内核已启用配置的 obj-$(CONFIG_X)，保留其他符号（如 pinctrl-tuna
		# 需要 SoC 的 pinctrl-msm，后者同在 Makefile 中但开关关闭）。
		python3 -I - "$T/$dir" "$MO/extra.symvers" "$opts" "$O/include/config/auto.conf" $SYMS <<'PY'
import os, re, sys
d, out, opts, autoconf, files = sys.argv[1], sys.argv[2], set(sys.argv[3].split()), sys.argv[4], sys.argv[5:]
on = set(opts)
if os.path.isfile(autoconf):
	on |= {l.split("=")[0] for l in open(autoconf) if re.match(r"CONFIG_\w+=[ym]$", l.strip())}
mine = set()
for f in ("Makefile", "Kbuild"):
	p = os.path.join(d, f)
	if os.path.isfile(p):
		t = open(p, errors="ignore").read().replace("\\\n", " ")
		for m in re.finditer(r"^\s*obj-(m|\$\((CONFIG_\w+)\))\s*[:+]?=\s*(.+)$", t, re.M):
			if m.group(1) == "m" or m.group(2) in on:
				mine |= {o[:-2].replace("-", "_") for o in m.group(3).split() if o.endswith(".o")}
with open(out, "w") as w:
	for f in files:
		if not os.path.isfile(f):
			continue
		for line in open(f, errors="ignore"):
			cols = line.rstrip("\n").split("\t")
			if len(cols) > 2 and os.path.basename(cols[2]).replace("-", "_") in mine:
				continue
			w.write(line)
PY
		set +e
		# shellcheck disable=SC2086
		"${KMAKE[@]}" -k M="$T/$dir" MO="$MO" modules -j"$J" KBUILD_EXTRA_SYMBOLS="$MO/extra.symvers" $vars \
			NOSTDINC_FLAGS="-nostdinc -I$P/inc -I$S/include -I$S/include/uapi -idirafter $W/inc8750 -idirafter $C -idirafter $S" \
			KCFLAGS="-Wno-error -include $CONF $defs" > "$LOG/$tag.log" 2>&1
		rc=$?
		set -e
		# 单个文件编译失败会导致整个目录中断（例如 msm8750 时钟目录中 tcsrcc-tuna 曾连带阻断其他 11 个模块）：
		# 对未能产出的模块逐个仅开其自身配置开关单独重试
		if [ $rc -ne 0 ] && [ "$(echo $names | wc -w)" -gt 1 ]; then
			for n in $names; do
				[ -n "$(find "$MO" -name "$n.ko" -o -name "$(echo "$n" | tr '_' '-').ko" | head -1)" ] && continue
				o1=$(python3 -I - "$T/$dir" "$n" <<'PY2'
import os, re, sys
d, n = sys.argv[1], sys.argv[2]
for f in ("Makefile", "Kbuild"):
	p = os.path.join(d, f)
	if os.path.isfile(p):
		t = open(p, errors="ignore").read().replace("\\\n", " ")
		for m in re.finditer(r"^\s*obj-\$\((CONFIG_\w+)\)\s*[:+]?=\s*(.+)$", t, re.M):
			if any(o[:-2].replace("-", "_") == n for o in m.group(2).split()):
				print(m.group(1)); sys.exit(0)
PY2
)
				[ -n "$o1" ] || continue
				MO1=$MO-$n; mkdir -p "$MO1"; cp "$MO/extra.symvers" "$MO1/"
				set +e
				"${KMAKE[@]}" -k M="$T/$dir" MO="$MO1" modules -j"$J" KBUILD_EXTRA_SYMBOLS="$MO1/extra.symvers" "$o1=m" \
					CONFIG_OPLUS_SYSTEM_KERNEL_QCOM=y \
					NOSTDINC_FLAGS="-nostdinc -I$P/inc -I$S/include -I$S/include/uapi -idirafter $W/inc8750 -idirafter $C -idirafter $S" \
					KCFLAGS="-Wno-error -include $CONF $defs -D${o1}_MODULE=1" > "$LOG/$tag-$n.log" 2>&1
				set -e
				ko=$(find "$MO1" -name "$n.ko" -o -name "$(echo "$n" | tr '_' '-').ko" | head -1)
				[ -n "$ko" ] && cp "$ko" "$MO/" && [ -f "$MO1/Module.symvers" ] && SYMS="$SYMS $MO1/Module.symvers"
			done
		fi
		for n in $names; do
			ko=$(find "$MO" -name "$n.ko" -o -name "$(echo "$n" | tr '_' '-').ko" | head -1)
			if [ -n "$ko" ]; then
				# 输出中带上所属 pass 名称（与 Bazel 模块格式一致），供 check_op15_fallback.sh 区分
				# OnePlus 15 回退与 OnePlus 13 重试成功（walunt236/op13_kernel_6.18, 856d81f）
				echo "build_vendor: $n: built ($(basename "$P"): $dir)" | tee -a "$LOG/summary.txt"
				ok=$((ok + 1)); cp "$ko" "$OUTM/"
			else
				echo "build_vendor: $n: FAILED ($dir, make exit $rc)" | tee -a "$LOG/summary.txt"
			fi
		done
		[ $rc -eq 0 ] || grep -E ': (fatal )?error: |^ERROR: modpost' "$LOG/$tag.log" | sed -E "s|$T/||" | head -6 \
			| tee -a "$LOG/summary.txt" || true
		[ -f "$MO/Module.symvers" ] && case " $SYMS " in *" $MO/Module.symvers "*) ;; *) SYMS="$SYMS $MO/Module.symvers" ;; esac
	done < "$1"
	# 显式返回 0，避免循环末条测试返回 1 在 set -e 下中止脚本（run 45706583266 曾在 Makefile 重试后提前退出）
	return 0
}

# build <pass 目录> <目标模块列表> <纯 Makefile 模块搜索目录...>
build() {
	local P=$1 WANT=$2 T=$1/tree name pkg base needs n MO rc dir opts names tag vars defs o ko _l
	shift 2
	python3 -I "$ROOT/scripts/vendor_kbuild.py" "$P/modules.json" "$T" "$WANT" "$HAVE:$OUTM" "$P/plan.txt"
	# 按依赖分层（被依赖模块位于更浅层级），同层模块互不依赖可并行构建
	python3 -I - "$P/plan.txt" > "$P/levels.txt" <<'PY'
import sys
plan = [l.rstrip("\n").split("|") for l in open(sys.argv[1]) if l.strip()]
names = {p[0] for p in plan}
lvl = {}
for name, _pkg, _base, needs in plan:		# the plan is in dependency order
	lvl[name] = 1 + max([lvl.get(n, 0) for n in needs.split() if n in names] + [0])
for p in plan:
	print("%d|%s" % (lvl[p[0]], "|".join(p)))
PY
	: > "$P/failed"
	local level max
	max=$(cut -d'|' -f1 "$P/levels.txt" | sort -n | tail -1)
	for level in $(seq 1 "${max:-0}"); do
		while IFS='|' read -r _l name pkg base needs; do
			[ "$_l" = "$level" ] || continue
			for n in $needs; do
				if grep -qx "$n" "$P/failed"; then
					echo "build_vendor: $name: left out ($n failed)" | tee -a "$LOG/summary.txt"
					echo "$name" >> "$P/failed"; continue 2
				fi
			done
			while [ "$(jobs -rp | wc -l)" -ge "$J" ]; do wait -n || true; done
			(
				MO=$P/obj/$name
				mkdir -p "$MO"
				# 子 shell 继承了 set -e：若 make 失败直接退出将漏写 .result，导致该模块既不计入成功也不计入
				# $P/failed 与 summary，后续也无法重试
				rc=0
				MAKEFLAGS="$JOBSERVER" "${KMAKE[@]}" -k M="$T/$pkg" MO="$MO" OPMOD="$base" modules KBUILD_EXTRA_SYMBOLS="$SYMS" \
					NOSTDINC_FLAGS="-nostdinc -I$P/inc -I$S/include -I$S/include/uapi -idirafter $W/inc8750 -idirafter $C -idirafter $S" \
					KCFLAGS="-Wno-error -include $CONF" > "$LOG/$(basename "$P")-$name.log" 2>&1 || rc=$?
				echo "$rc $MO/$base.ko" > "$MO/.result"
			) < /dev/null &
		done < "$P/levels.txt"
		wait
		# 按计划顺序收集本层构建结果
		while IFS='|' read -r _l name pkg base needs; do
			[ "$_l" = "$level" ] || continue
			MO=$P/obj/$name
			[ -d "$MO" ] || continue
			rc=1; ko=$MO/$base.ko
			[ -f "$MO/.result" ] && read -r rc ko < "$MO/.result"
			if [ "$rc" -ne 0 ] || [ ! -f "$ko" ]; then
				echo "build_vendor: $name: FAILED ($(basename "$P"), make exit $rc)" | tee -a "$LOG/summary.txt"
				grep -E ': (fatal )?error: |^ERROR: modpost' "$LOG/$(basename "$P")-$name.log" | sed -E "s|$T/||" | head -6 \
					| tee -a "$LOG/summary.txt" || true
				echo "$name" >> "$P/failed"
				continue
			fi
			echo "build_vendor: $name: built ($(basename "$P"))" | tee -a "$LOG/summary.txt"
			ok=$((ok + 1))
			SYMS="$SYMS $MO/Module.symvers"
			cp "$ko" "$OUTM/"
		done < "$P/levels.txt"
	done
	# 对仅因缺少本 pass 另一模块导出符号（Bazel 目标未显式声明依赖，如 OnePlus 13 的 tri_key、
	# sensor_feedback 调用 kernel_fb 的 oplus_kevent_fb，magnetic_cover 调用 magcvr_notify）而链接失败的模块，
	# 在本 pass 内（先于 Makefile 模块与下一 pass）重试重链接，以确保霍尔传感器等依赖模块和本树符号完整匹配
	local r
	for r in 1 2 3; do
		again=0
		retry_round "$(basename "$P") relink round $r" "$P"
		[ "$again" -eq 1 ] || break
	done
	# 构建纯 Makefile 定义的目标模块：每个目录启用对应配置开关（=m 及 C 宏）编译一次
	python3 -I "$ROOT/scripts/vendor_mkplan.py" "$T" "$WANT" "$HAVE:$OUTM" "$P/mkplan.txt" "$@"
	mk_loop "$P/mkplan.txt"
	mk_again
	return 0
}

# mk_again（使用 build() 的 P、T）：对仅因缺少后置目录导出符号而链接失败的 Makefile 目录重试构建
# （如 oplus_f2fslog_storage、oplus_uprobe 依赖后构建目录 oplus_storage_log 的 pr_storage，
# 以及调度器组 sched_assist -> frame_boost -> task_overload），持续至无新进展。WALT 构建后也会调用一次（schedinfo 依赖 WALT）。
mk_again() {
	local round before
	for round in 1 2 3; do
		python3 -I - "$P/mkplan.txt" "$P/mkplan2.txt" "$OUTM" "$LOG" "$(basename "$P")" <<'PY'
import os, re, sys
plan, out, outm, log, pas = sys.argv[1:]
have = {f[:-3].replace("-", "_") for f in os.listdir(outm) if f.endswith(".ko")}
keep = []
for line in open(plan):
	d, opts, names = line.rstrip("\n").split("|")
	missing = [n for n in names.split() if n.replace("-", "_") not in have]
	if not missing:
		continue
	tag = pas + "-mk-" + d.replace("/", "_")
	logs = [os.path.join(log, tag + ".log")] + [os.path.join(log, tag + "-" + n + ".log") for n in missing]
	text = "".join(open(l, errors="ignore").read() for l in logs if os.path.isfile(l))
	if re.search(r"^ERROR: modpost: .* undefined!", text, re.M) and not re.search(r": (fatal )?error: ", text):
		keep.append("%s|%s|%s\n" % (d, opts, " ".join(missing)))
open(out, "w").write("".join(keep))
PY
		[ -s "$P/mkplan2.txt" ] || break
		echo "build_vendor: $(wc -l < "$P/mkplan2.txt") Makefile directories again, for symbols built after them (round $round)" | tee -a "$LOG/summary.txt"
		before=$(ls "$OUTM" | wc -l)
		mk_loop "$P/mkplan2.txt"
		[ "$(ls "$OUTM" | wc -l)" -gt "$before" ] || break
	done
	return 0
}

# 输出尚无任何 pass 构建出的目标模块列表（原厂加载列表减去已有产物），每行一个模块名
still_wanted() {
	O=$O python3 -I - "$1" "$HAVE" "$OUTM" "$ST/first_stage.load" "$ST/vendor_dlkm.load" "$ST/system_dlkm.load" \
		"$ST/../no-source.txt" <<'PY'
import os, sys
out, have, outm, *lists = sys.argv[1:]
nosrc = lists.pop()
c = lambda n: os.path.basename(n.strip()).removesuffix(".ko").replace("-", "_")
# (and WALT's modules, scripts/build_walt.sh: out/waltmods next to out/vendormods)
waltm = os.path.join(os.path.dirname(outm), "waltmods")
got = {c(f) for d in (have, outm, waltm) if os.path.isdir(d) for f in os.listdir(d)}
# what the kernel has built in (xhci-sideband, drm_display_helper: =y in our GKI)
builtin = os.path.join(os.environ.get("O", ""), "modules.builtin")
if os.path.isfile(builtin):
	got |= {c(l) for l in open(builtin) if l.strip()}
skip = {c(l) for l in open(nosrc) if l.strip() and not l.startswith("#")} if os.path.isfile(nosrc) else set()
want = []
for l in lists:
	for line in open(l):
		n = c(line)
		if n and n not in got and n not in skip and n not in want:
			want.append(n)
open(out, "w").write("".join(n + ".ko\n" for n in want))
print(len(want))
PY
}

# retry_round <标签> <pass 目录...>：重试此前仅因所依赖符号尚未就绪（现已全部出现在 SYMS 中）
# 或前置依赖模块刚构建完成而被跳过的模块。若有新模块成功则置 again=1。
retry_round() {
	local label=$1 tag P name pkg base needs missing L MO _l _n
	shift
	tag=$(echo "$label" | tr -c 'A-Za-z0-9\n' '_')
	# 汇总截至目前所有已导出符号
	cat $SYMS "$O/Module.symvers" "$S/Module.symvers" 2>/dev/null | awk '{ print $2 }' | sort -u > "$W/exported.txt"
	ls "$OUTM" "$HAVE" "$ROOT/out/waltmods" 2>/dev/null | sed -n 's/\.ko$//p' | sort -u \
		| grep -vxF -f "$W/sg-held.txt" > "$W/built.txt" || true
	again=0
	echo "$label: $(wc -l < "$W/exported.txt") symbols exported, $(wc -l < "$W/built.txt") modules built; passes: $*" >> "$LOG/retry.txt"
	for P in "$@"; do
		[ -f "$P/failed" ] || echo "second chance: no $P/failed" >> "$LOG/retry.txt"
		[ -f "$P/failed" ] && [ -f "$P/levels.txt" ] || continue
		while read -r name; do
			pkg=; base=; needs=
			IFS='|' read -r _l _n pkg base needs < <(awk -F'|' -v n="$name" '$2 == n' "$P/levels.txt") || true
			[ -n "$pkg" ] || { echo "second chance: $name: not in $(basename "$P")'s plan" >> "$LOG/retry.txt"; continue; }
			grep -qx "$base" "$W/built.txt" && continue
			# 调度器模块组必须与 sched_assist 来自同一源码树（见下文说明）
			case " $SCHED_GROUP " in *" $base "*)
				if [ -n "$SG_ONLY_OP13" ]; then [ "$(basename "$P")" = op13 ] || continue
				else [ "$(basename "$P")" != op13 ] || continue; fi ;;
			esac
			L=$LOG/$(basename "$P")-$name.log
			if [ -f "$L" ]; then
				grep -q '^ERROR: modpost: .* undefined!' "$L" || { echo "second chance: $name: not a link failure" >> "$LOG/retry.txt"; continue; }
				grep -qE ': (fatal )?error: ' "$L" && { echo "second chance: $name: compile errors" >> "$LOG/retry.txt"; continue; }
				sed -n -E 's/^ERROR: modpost: "([^"]+)" .* undefined!/\1/p' "$L" | sort -u > "$W/need.txt"
				if [ -n "$(comm -23 "$W/need.txt" "$W/exported.txt")" ]; then
					echo "second chance: $name: still missing $(comm -23 "$W/need.txt" "$W/exported.txt" | head -3 | tr '\n' ' ')" >> "$LOG/retry.txt"
					continue
				fi
			else
				# 因依赖失败而被跳过的模块：检查所需依赖现是否均已就绪
				missing=0
				for d in $needs; do grep -qx "$d" "$W/built.txt" || missing=1; done
				[ "$missing" -eq 0 ] || continue
			fi
			MO=$P/obj/$name
			mkdir -p "$MO"
			set +e
			MAKEFLAGS="$JOBSERVER" "${KMAKE[@]}" -k M="$P/tree/$pkg" MO="$MO" OPMOD="$base" modules KBUILD_EXTRA_SYMBOLS="$SYMS" \
				NOSTDINC_FLAGS="-nostdinc -I$P/inc -I$S/include -I$S/include/uapi -idirafter $W/inc8750 -idirafter $C -idirafter $S" \
				KCFLAGS="-Wno-error -include $CONF" > "$L.$tag" 2>&1
			set -e
			if [ -f "$MO/$base.ko" ]; then
				echo "build_vendor: $name: built ($(basename "$P"), $label)" | tee -a "$LOG/summary.txt"
				cp "$MO/$base.ko" "$OUTM/"; ok=$((ok + 1)); again=1
				echo "$base" >> "$W/built.txt"
				[ -f "$MO/Module.symvers" ] && SYMS="$SYMS $MO/Module.symvers"
			else
				echo "build_vendor: $name: FAILED again ($(basename "$P"), $L.$tag)" | tee -a "$LOG/summary.txt"
				grep -E ': (fatal )?error: |^ERROR: modpost' "$L.$tag" | head -4 | tee -a "$LOG/summary.txt" || true
				# 更新日志供下一轮依据本次重试结果判断
				cp "$L.$tag" "$L"
			fi
		done < "$P/failed"
	done
	return 0
}

# pass 1：OnePlus 13 自有 6.6 代码树，合并 Qualcomm touch-drivers、SM8850 包中的 NFC 驱动
# 及 OnePlus 13 原厂 vendor 内核的驱动目录
P1=$W/op13
prepare "$P1" "$ROOT/src/mods8750"
# 应用非 API 变更类修复：6.18 告警与日志刷屏抑制（scripts/vendor_fix.py；build_display.sh 复用的显示驱动也会受益）
python3 -I "$ROOT/scripts/vendor_fix.py" "$P1/tree"
# oplus_fix.py 在找不到目标文本时会静默跳过，可能导致 OnePlus 13 驱动漏修或失败后回退到 OnePlus 15。
# 此处强制校验关键修复均已落地：<树内相对路径>|<必须包含的文本> 或 |!<不得包含的文本>（walunt236/op13_kernel_6.18, c054cc4）
fixbad=
while IFS='|' read -r rel want; do
	f=$P1/tree/$rel
	if [ ! -f "$f" ]; then
		echo "build_vendor: fix check: no $rel in the OnePlus 13 tree"; fixbad=1; continue
	fi
	case $want in
	!*) ! grep -qF -- "${want#!}" "$f" || { echo "build_vendor: fix check: $rel still has '${want#!}'"; fixbad=1; } ;;
	*) grep -qF -- "$want" "$f" || { echo "build_vendor: fix check: $rel lacks '$want'"; fixbad=1; } ;;
	esac
done <<'FIXES'
vendor/qcom/opensource/datarmnet-ext/shs/rmnet_shs_main.c|numa_drop_add(&DATARMNETe95ad852b4->
vendor/qcom/opensource/datarmnet-ext/perf/rmnet_perf_tcp.c|!tcp_hashinfo
vendor/oplus/kernel/mm/mm_osvelte/lowmem-dbg.c|kill_pid(task_tgid(bad_process), SIGABRT, 1);
vendor/oplus/kernel/mm/mm_osvelte/memstat.h|op13: 6.18's ashmem is Rust
vendor/oplus/kernel/charger/v2/charger_ic/oplus_hal_adsp.c|op13_fw_usb_type(resp_msg->value) : resp_msg->value;	/* op13 */
vendor/qcom/opensource/dataipa/drivers/platform/msm/gsi/gsi.c|an error, not BUG() (scripts/oplus_fix.py)
vendor/oplus/kernel/dfr/common/shutdown_detect/shutdown_detect.c|!bdev->bd_inode
vendor/qcom/opensource/wlan/qca-wifi-host-cmn/qdf/linux/src/qdf_nbuf_frag.c|page_frag_cache_drain(pf_cache);
vendor/qcom/opensource/wlan/qcacld-3.0/core/hdd/src/wlan_hdd_cfg80211.c|no link id here (vendor_fix618.py)
vendor/qcom/opensource/wlan/qcacld-3.0/core/hdd/inc/wlan_hdd_main.h|dev_ptr->wiphy
vendor/qcom/opensource/wlan/qcacld-3.0/core/pld/src/pld_pcie.c|enum cnss_driver_status status)
FIXES
sa_common=$P1/tree/vendor/oplus/kernel/cpu/sched/sched_assist/sa_common.h
if [ ! -f "$sa_common" ]; then
	echo "build_vendor: fix check: no sa_common.h in the OnePlus 13 tree"; fixbad=1
elif [ "${OP13_HMBIRD:-0}" = 1 ]; then
	grep -qF -- 'task->sched_class == &ext_sched_class' "$sa_common" \
		|| { echo "build_vendor: fix check: sa_common.h lacks 'task->sched_class == &ext_sched_class'"; fixbad=1; }
else
	! grep -qF -- 'task->sched_class == &ext_sched_class' "$sa_common" \
		|| { echo "build_vendor: fix check: OP13_HMBIRD=0 but sa_common.h still has 'task->sched_class == &ext_sched_class'"; fixbad=1; }
fi
hybridmain=$P1/tree/vendor/oplus/kernel/mm/hybridswap_zram/hybridswap/hybridmain.c
if [ ! -f "$hybridmain" ]; then
	echo "build_vendor: fix check: no hybridmain.c in the OnePlus 13 tree"; fixbad=1
else
	grep -qF -- 'cgroup_add_dfl_cftypes' "$hybridmain" \
		|| { echo "build_vendor: fix check: hybridmain.c lacks 'cgroup_add_dfl_cftypes'"; fixbad=1; }
	! grep -qF -- 'cgroup_add_legacy_cftypes' "$hybridmain" \
		|| { echo "build_vendor: fix check: hybridmain.c still has 'cgroup_add_legacy_cftypes'"; fixbad=1; }
fi
[ -z "$fixbad" ] || { echo "build_vendor: a OnePlus 13 driver fix did not land (above)"; exit 1; }
echo "build_vendor: fix check: the OnePlus 13 tree has its driver fixes"
if [ -d "$ROOT/src/touch-drivers" ]; then
	# 源目录可能是共享检出的软链接，始终复制到私有目录后再打补丁和生成 Kbuild。
	touch_tree="$P1/tree/vendor/qcom/opensource/touch-drivers"
	mkdir "$touch_tree"
	(set -o pipefail
	 tar -C "$ROOT/src/touch-drivers" --exclude=./.git -cf - . | tar -C "$touch_tree" -xf -)
	BZL_MACROS=$ROOT/src/mods8750/kernel_platform/oplus/bazel python3 -I "$ROOT/scripts/bzl_eval.py" "$P1/tree" \
		"$P1/touch.json" vendor/qcom/opensource/touch-drivers
	python3 -I - "$P1/modules.json" "$P1/touch.json" <<'PY'
import json, sys
a, b = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
a["modules"] += b["modules"]; a["headers"].update(b["headers"])
json.dump(a, open(sys.argv[1], "w"))
PY
	python3 -I "$REF/k618_fix618.py" "$P1/tree/vendor/qcom/opensource/touch-drivers" | grep -v 'k618_fix618: 0 files changed' || true
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$P1/tree/vendor/qcom/opensource/touch-drivers"
fi
mkdir -p "$P1/tree/vendor/oplus8850/kernel" && cp -r --reflink=auto "$ROOT/src/mods8850/vendor/oplus/kernel/nfc" "$P1/tree/vendor/oplus8850/kernel/"
python3 -I "$REF/k618_fix618.py" "$P1/tree/vendor/oplus8850" | grep -v 'k618_fix618: 0 files changed' || true
python3 -I "$ROOT/scripts/vendor_fix618.py" "$P1/tree/vendor/oplus8850"
if [ -d "$ROOT/src/msm8750/drivers" ]; then
	mkdir -p "$P1/tree/msm8750" && cp -r --reflink=auto "$ROOT/src/msm8750/drivers" "$P1/tree/msm8750/"
	python3 -I "$REF/k618_fix618.py" "$P1/tree/msm8750" | grep -v 'k618_fix618: 0 files changed' || true
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$P1/tree/msm8750"
fi
# 使用 vendor_fix618.py 适配后的 SM8750 qcacld 驱动。
build "$P1" "$ST/first_stage.load:$ST/vendor_dlkm.load:$ST/system_dlkm.load" \
	vendor/oplus vendor/st vendor/nxp vendor/oplus8850 vendor/qcom/opensource msm8750


# OnePlus 调度器模块组共享一个由 sched_assist 分配的每任务结构体（sa_common_struct.h），
# 其布局在 OnePlus 13 与 OnePlus 15 代码树之间存在字段偏移差异（如中间插入了 QOS_SCHED 字段）：
# 若混用两棵树构建的成员，读写偏移将错乱。因此整个组必须统一来源：若 OnePlus 13 的 sched_assist
# 构建成功，则禁止从 OnePlus 15 构建同组成员（未建出者暂留给二次重试或放弃）；否则弃用 pass 1 的
# 已构建成员，交由 pass 2 随 OnePlus 15 的 sched_assist 一同构建。
SCHED_GROUP="oplus_bsp_sched_assist oplus_bsp_frame_boost oplus_bsp_task_overload oplus_bsp_task_sched
	oplus_bsp_schedinfo oplus_bsp_schedtune oplus_bsp_qos_sched oplus_bsp_task_cpustats osml_monitor
	ua_cpu_ioctl oplus_btuart_ux oplus_wq_dynamic_priority oplus_binder_strategy oplus_locking_strategy
	oplus_bsp_uxmem_opt oplus_bsp_dynamic_readahead oplus_bsp_dfr_kp_freeze_detect
	oplus_bsp_dfr_fdleak_check oplus_bsp_hybridswap_zram oplus_lock_torture
	oplus_bsp_geas_system"
# （oplus_bsp_geas_system 也归入同组：它链接 frame_boost 的 cfbt_update_cx_voting_state，且通过
# geas_ctrl.h 与 game_opt 通信，两棵树的命令枚举不同（OnePlus 15 新增 UPDATE_CPU_LPM）。其在 pass 1
# 失败仅因 Makefile 目录 frame_boost 在其后构建，二次重试时即可成功。）
SCHED_GROUP=$(echo $SCHED_GROUP)
SG_ONLY_OP13=
: > "$W/sg-held.txt"
if [ -f "$OUTM/oplus_bsp_sched_assist.ko" ]; then
	echo "build_vendor: the OnePlus 13's sched_assist: its scheduler group only from the OnePlus 13's tree" | tee -a "$LOG/summary.txt"
	SG_ONLY_OP13=1
	# 尚未构建的同组成员在 pass 2 中视作已拥有（防止在 pass 2 被直接或作为依赖构建）；
	# 下方二次重试仍会继续尝试 OnePlus 13 版本（如 schedinfo 需等 WALT 构建完成）
	for m in $SCHED_GROUP; do
		[ -f "$OUTM/$m.ko" ] && continue
		: > "$HAVE/$m.ko"; echo "$m" >> "$W/sg-held.txt"
		echo "build_vendor: $m: not from the OnePlus 15's tree (the OnePlus 13's sched_assist)" | tee -a "$LOG/summary.txt"
	done
else
	for m in $SCHED_GROUP; do
		[ -f "$OUTM/$m.ko" ] || continue
		rm -f "$OUTM/$m.ko"; ok=$((ok - 1))
		echo "build_vendor: $m: the OnePlus 13's set aside (sched_assist is the OnePlus 15's)" | tee -a "$LOG/summary.txt"
	done
fi

# pass 2：从 OnePlus 15 的 6.12 代码树补全仍缺失的模块
# 跳过在 pass 1 已无编译错误、仅在 modpost 阶段缺符号的模块（如等待后置 SoC leds_qti_flash 的 camera）：
# 二次重试第 1 轮可在数秒内直接链接 pass 1 的目标文件。
n=$(still_wanted "$W/wanted2.txt")
if [ "$n" -gt 0 ] && [ -f "$P1/failed" ]; then
	python3 -I - "$W/wanted2.txt" "$P1/failed" "$LOG" <<'PY'
import os, re, sys
want_p, fail_p, log_d = sys.argv[1:4]
defer = set()
for line in open(fail_p):
	name = line.strip()
	if not name:
		continue
	lp = os.path.join(log_d, f"op13-{name}.log")
	if os.path.isfile(lp):
		t = open(lp, errors="ignore").read()
		if re.search(r"^ERROR: modpost: .* undefined!", t, re.M) and not re.search(r": (fatal )?error: ", t):
			defer.add(name.replace("-", "_"))
if defer:
	# Also defer camera_extension when camera is deferred
	if "camera" in defer:
		defer.add("camera_extension")
	kept = [l for l in open(want_p) if l.strip().removesuffix(".ko").replace("-", "_") not in defer]
	open(want_p, "w").write("".join(kept))
	print("build_vendor: deferring %d pass-1 link-only modules to second chance: %s" % (len(defer), " ".join(sorted(defer))))
PY
	n=$(wc -l < "$W/wanted2.txt")
fi
echo "build_vendor: pass 1 built $ok; $n still wanted, from the OnePlus 15's 6.12 tree" | tee -a "$LOG/summary.txt"
if [ "$n" -gt 0 ]; then
	P2=$W/op15
	prepare "$P2" "$ROOT/src/mods8850" 6.12
	SKIP_MODS="qca_cld3_kiwi_v2 qca_cld3_peach qca_cld3_peach_v2" \
		build "$P2" "$W/wanted2.txt" vendor/oplus vendor/qcom/opensource
fi

# 构建 WALT（scripts/build_walt.sh：sched-walt、sched-penalty、oplus_bsp_close_loop）：
# 它依赖刚刚构建好的 OnePlus 调度器模块，同时后续重试的 OnePlus schedinfo（walt_rq）与后置 SoC
# 模块 hung_task_enh、cpu_mpam（WALT 任务数据）又依赖它。产物位于 out/waltmods，失败模块跳过。
set +e
bash "$ROOT/scripts/build_walt.sh" > "$LOG/walt.txt" 2>&1
set -e
grep -E '^build_walt: |: (fatal )?error: |^ERROR: modpost' "$LOG/walt.txt" | tee -a "$LOG/summary.txt" || true
WSYMS=
[ -f "$ROOT/out/waltmods/sched-walt.ko" ] && WSYMS=$(find "$ROOT/out/walt" -name Module.symvers | tr '\n' ' ')
SYMS="$SYMS $WSYMS"
# 重试依赖 WALT 的 OnePlus 13 Makefile 模块（如 schedinfo）
if [ -n "$WSYMS" ]; then
	P=$P1; T=$P1/tree
	mk_again
fi

# 后置 SoC 模块：部分 SoC 模块在早期构建时因依赖 OnePlus 模块（例如 OnePlus 13 的充电驱动
# oplus_chg_v2 导出的 qti_battery_charger_get_prop、register_hboost_event_notifier 供闪光灯 LED
# 与 qcom-hv-haptics 使用）而被剔除。此处将仍需要的被剔除模块逐一单独重试（输出到 out/soc-late，
# 完成后还原 SoC 树原 Kbuild）。
still_wanted "$W/wanted-late.txt" > /dev/null
# 需要完整 WALT（struct walt_task_struct）而非其桩定义的 SoC 模块
WALT_USERS="hung_task_enh cpu_mpam"
if [ -s "$ROOT/out/soc-dropped.txt" ] && [ -f "$S/Kbuild" ]; then
	cp "$S/Kbuild" "$W/soc-Kbuild.saved"
	# SoC 树先前是就地构建的，6.18 拒绝在存在 modules.order 的树上执行分离输出构建（MO=），
	# 报 "The external module source tree is not clean"（run 45427714881 曾因此全军覆没），故暂移该文件
	[ -f "$S/modules.order" ] && mv "$S/modules.order" "$W/soc-modules.order.saved"
	# 不要加入内核自身的 Module.symvers：modpost 会自动读取，重复传入会导致所有内核符号报重复导出（test-48）
	LSYMS="$S/Module.symvers $(find "$W" -name Module.symvers 2>/dev/null | tr '\n' ' ') \
$(find "$ROOT/out/oplus" "$ROOT/out/extra" -name Module.symvers 2>/dev/null | tr '\n' ' ') \
$(ls "$ROOT"/out/tp-log/*.symvers 2>/dev/null | tr '\n' ' ') $WSYMS"
	while read -r m; do
		k=$(basename "$m" | tr '-' '_')
		grep -qx "$k.ko" "$W/wanted-late.txt" || continue
		MO=$ROOT/out/soc-late/$k
		rm -rf "$MO" && mkdir -p "$MO"
		SOC_CFG=$ROOT/out/soc-kconfig/.config.soc
		[ -f "$SOC_CFG" ] || SOC_CFG=$ROOT/out/soc-kconfig/.config
		python3 -I "$REF/k618_soc_kbuild.py" kbuild "$S" "$SOC_CFG" "$O/.config" "$m" \
			> "$LOG/soc-late-$k.log" 2>&1 || continue
		# SoC 树默认未启用 WALT（走 walt.h 桩定义）；待 WALT 构建后为读取 WALT 任务数据的模块开启对应宏
		kc=
		case " $WALT_USERS " in *" $k "*) [ -n "$WSYMS" ] && kc="-DCONFIG_SCHED_WALT_MODULE=1" ;; esac
		set +e
		"${KMAKE[@]}" M="$S" MO="$MO" -j"$J" modules KBUILD_EXTRA_SYMBOLS="$LSYMS" ${kc:+KCFLAGS="$kc"} >> "$LOG/soc-late-$k.log" 2>&1
		set -e
		ko=$(find "$MO" -name "$(basename "$m").ko" | head -1)
		if [ -n "$ko" ]; then
			echo "build_vendor: $k: built (SoC, after OnePlus' modules)" | tee -a "$LOG/summary.txt"
			cp "$ko" "$OUTM/"; ok=$((ok + 1))
		else
			echo "build_vendor: $k: FAILED (SoC, late)" | tee -a "$LOG/summary.txt"
			grep -E ': (fatal )?error: |^ERROR: modpost' "$LOG/soc-late-$k.log" | head -4 | tee -a "$LOG/summary.txt" || true
		fi
	done < "$ROOT/out/soc-dropped.txt"
	cp "$W/soc-Kbuild.saved" "$S/Kbuild"
	[ -f "$W/soc-modules.order.saved" ] && mv "$W/soc-modules.order.saved" "$S/modules.order"
fi

# 二次重试：针对此前仅因依赖尚未就绪而失败的模块（包括现已由后置模块、后置 SoC 模块如 swr_haptics
# 依赖 qcom-hv-haptics 的 register_hboost_event_notifier，或另一 pass 模块如 file_read_record 依赖
# mm_osvelte 的 oplus_read_mm_config 导出的符号），以及因依赖失败被跳过但现依赖已就绪的模块。
# 最多两轮，以便第一轮构建出的模块解锁后续模块。
LATE=$(find "$ROOT/out/soc-late" -name Module.symvers 2>/dev/null | tr '\n' ' ')
SYMS="$SYMS $LATE"
for round in 1 2; do
	retry_round "second chance round $round" "$P1" ${P2:+"$P2"}
	[ "$again" -eq 1 ] || break
done

# 构建 HMBird II 的 oplus_bsp_sched_ext（scripts/build_walt.sh hmbird）：依赖 WALT 及
# oplus_locking_strategy（g_opt_enable），而后者在 OnePlus 13 树中直到二次重试才构建完成
if [ "${OP13_HMBIRD:-1}" = 1 ]; then
	if [ -f "$ROOT/out/waltmods/sched-walt.ko" ]; then
		set +e
		bash "$ROOT/scripts/build_walt.sh" hmbird > "$LOG/hmbird.txt" 2>&1
		set -e
		grep -E '^build_walt: |: (fatal )?error: |^ERROR: modpost' "$LOG/hmbird.txt" | tee -a "$LOG/summary.txt" || true
	fi
else
	rm -f "$OUTM/oplus_bsp_sched_ext.ko" "$ROOT/out/waltmods/oplus_bsp_sched_ext.ko"
	sed -i '/^oplus_bsp_sched_ext$/d' "$ROOT/out/waltmods.list" 2> /dev/null || true
	echo "build_vendor: HMBird II disabled (OP13_HMBIRD=0); skipping oplus_bsp_sched_ext" | tee -a "$LOG/summary.txt"
fi

n=$(still_wanted "$LOG/failed.txt")
# 被排除列表跳过（如启用 memcomp 时的 oplus_bsp_hybridswap_zram）的成员不计入失败
for d in $MODS_DROP; do sed -i "/^$d\$/d" "$W/sg-held.txt"; done
# 将 pass 2 暂留且最终仍未构建成功的调度器模块组成员追加到 failed.txt
for m in $(cat "$W/sg-held.txt"); do
	[ -f "$OUTM/$m.ko" ] || { echo "$m.ko" >> "$LOG/failed.txt"; n=$((n + 1)); }
done
ls "$OUTM" | sed 's/\.ko$//' > "$ROOT/out/vendormods.list"
echo "build_vendor: built $ok; not built: $n (failed.txt)" | tee -a "$LOG/summary.txt"
if [ "$n" -ne 0 ]; then
	echo "build_vendor: remaining missing modules after retries" | tee -a "$LOG/summary.txt"
	tee -a "$LOG/summary.txt" < "$LOG/failed.txt"
fi
[ "$n" -eq 0 ]
