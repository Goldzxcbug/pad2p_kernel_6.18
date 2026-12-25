#!/bin/bash
# build_extra.sh: 从 OnePlus 13 自有 6.6 源码（src/mods8750/vendor/oplus/kernel）构建基础启动之外的
# OnePlus 驱动，以 out/gki、SoC 构建产物及 build_oplus.sh 产物为基底进行树外编译。目前包含触控驱动
# （基于 SPI 的 Synaptics TCM，原厂设备树中为 "synaptics,tcm-spi-hbp"：oplus_bsp_synaptics_tcm2）及其依赖——
# 触控事件通知器、OnePlus 触控辅助模块、固件更新辅助、/proc/devinfo（device_info）以及日志核心
# netlink（olc，原厂一阶段模块）。
#
# 每个模块都从副本构建，并按 OnePlus 原厂 Bazel 定义（oplus_local_modules.bzl 中的源码、宏定义、
# 头文件路径）现场生成 Kbuild；6.6 原厂 Makefile 依赖的配置选项在本内核中并不存在。失败的模块会连同
# 依赖它的模块一并跳过。产物汇总至 out/extramods，各模块日志保存在 out/extra-log。
set -e
. "$(dirname "$0")/env.sh"
SRC=$ROOT/src/mods8750/vendor/oplus/kernel
W=$ROOT/out/extra
OUTM=$ROOT/out/extramods
LOG=$ROOT/out/extra-log
[ -f "$S/Module.symvers" ] || { echo "build_extra: build the SoC modules first"; exit 1; }
rm -rf "$W" "$OUTM" && mkdir -p "$W/inc/soc/oplus/dft" "$OUTM" "$LOG"
# 按 OnePlus Bazel 构建暴露的路径布置头文件（<soc/oplus/...>）
# 强制引入 SoC 配置，与 techpack 保持一致（见 env.sh）
CONF=$W/soc-autoconf.h
soc_autoconf "$CONF"
ln -s "$SRC/boot/include" "$W/inc/soc/oplus/system"
ln -s "$SRC/boot/include" "$W/inc/soc/oplus/boot"
ln -s "$SRC/dft/include/olc.h" "$W/inc/soc/oplus/dft/olc.h"
ln -s "$SRC/device_info/device_info/bazel/device_info.h" "$W/inc/soc/oplus/device_info.h"
ln -s "$SRC/touchpanel/touchpanel_notify/bazel/touchpanel_event_notify.h" "$W/inc/soc/oplus/touchpanel_event_notify.h"
# 从 OnePlus 13 代码树覆写 SoC 仓库指向 OnePlus 目录的其余头文件软链接（见 env.sh）
oplus_overlay "$W/inc" "$ROOT/src/mods8750/vendor/oplus"
# Synaptics 驱动同时引用 oplus_touchscreen_v2 的头文件；各副本保留原目录名以兼容 ../<目录名>/... 相对包含
TPV2=$W/oplus_touchscreen_v2

# 名称 | 目录 | 目标文件 (module-y) | 额外编译参数 | 依赖模块（本列表内）
SETS=(
	"device_info|device_info/device_info|device_info.o|-DCONFIG_OPLUS_FEATURE_OPROJECT_MODULE=1|"
	"olc|dft/common/olc|olc_main.o olc_debug.o||"
	"oplus_bsp_tp_notify|touchpanel/touchpanel_notify|touchpanel_event_notify.o||"
	"oplus_bsp_fw_update|touchpanel/kernelFwUpdate|kernelFwUpdate.o||"
	"oplus_bsp_tp_custom|touchpanel/oplus_touchscreen_v2|touch_custom/touch.o|-DCONFIG_OPLUS_FEATURE_OPROJECT=1|"
	# 按原厂 Bazel 宏定义编译，启用异常上报的 olc 路径（原厂模块链接至 olc）
	"oplus_bsp_synaptics_tcm2|touchpanel/synaptics_hbp|syna_tcm2.o tcm/synaptics_touchcom_core_v1.o tcm/synaptics_touchcom_core_v2.o tcm/synaptics_touchcom_func_base.o tcm/synaptics_touchcom_func_touch.o tcm/synaptics_touchcom_func_reflash.o tcm/synaptics_touchcom_func_romboot.o syna_tcm2_platform_spi.o syna_tcm2_sysfs.o syna_tcm2_testing.o synaptics_common.o touchpanel_proc.o touch_comon_api/touch_comon_api.o touchpanel_autotest/touchpanel_autotest.o touchpanel_healthinfo/touchpanel_healthinfo.o touchpanel_healthinfo/touchpanel_exception.o|-DCONFIG_TOUCHPANEL_NOTIFY=1 -DCONFIG_TOUCHPANEL_OPLUS_MODULE=1 -DBUILD_BY_BAZEL=1 -DCONFIG_QCOM_PANEL_EVENT_NOTIFIER=1 -DCONFIG_OPLUS_FEATURE_OLC_MODULE=1 -I$TPV2 -I$TPV2/touchpanel_notify|oplus_bsp_tp_notify oplus_bsp_tp_custom oplus_bsp_fw_update device_info olc"
)
SYMS="$S/Module.symvers $(ls "$ROOT"/out/oplus/*/Module.symvers 2>/dev/null | tr '\n' ' ')"
ok=0; bad=0; failed=" "
for entry in "${SETS[@]}"; do
	IFS='|' read -r name dir objs defs needs <<< "$entry"
	for n in $needs; do
		case $failed in *" $n "*) echo "build_extra: $name: left out ($n failed)"; bad=$((bad + 1)); failed="$failed$name "; continue 2;; esac
	done
	D=$W/$(basename "$dir")
	cp -r --reflink=auto "$SRC/$dir" "$D"
	python3 -I "$REF/k618_fix618.py" "$D" | grep -v 'k618_fix618: 0 files changed' || true
	python3 -I "$ROOT/scripts/oplus_fix.py" "$D"
	# 抑制日志刷屏（scripts/vendor_fix.py）：仅作用于当前目录存在的文件
	python3 -I "$ROOT/scripts/vendor_fix.py" --if-present "$D"
	# trace 头文件按 OnePlus 目录布局从内核 include/trace 指向自身目录，改写为当前副本绝对路径
	grep -rlZ "TRACE_INCLUDE_PATH.*vendor/oplus/kernel/$dir" "$D" | xargs -0 -r \
		sed -i -E "s#(define[[:space:]]+TRACE_INCLUDE_PATH[[:space:]]+)[./]*vendor/oplus/kernel/$dir#\1$D#"
	# 优先搜索模块自身目录（Synaptics 驱动自带 oplus_touchscreen_v2 头文件副本）；
	# 与模块同名的单文件模块无需写 <name>-y，否则 kbuild 会将其视为自引用部件
	{
		echo "obj-m += $name.o"
		[ "$objs" = "$name.o" ] || echo "$name-y := $objs"
		echo "ccflags-y := -I\$(src) $defs"
	} > "$D/Kbuild"
	set +e
	"${KMAKE[@]}" M="$D" modules -j"$J" KBUILD_EXTRA_SYMBOLS="$SYMS" \
		NOSTDINC_FLAGS="-nostdinc -I$W/inc -I$S/include" KCFLAGS="-Wno-error -include $CONF" > "$LOG/$name.log" 2>&1
	rc=$?
	set -e
	if [ $rc -ne 0 ] || [ ! -f "$D/$name.ko" ]; then
		echo "build_extra: $name: FAILED (make exit $rc)"
		grep -E ': (fatal )?error: |^ERROR: modpost|WARNING: modpost: .*undefined' "$LOG/$name.log" | sed -E "s|$W/||" | head -12 || true
		bad=$((bad + 1)); failed="$failed$name "
		continue
	fi
	echo "build_extra: $name: built"
	ok=$((ok + 1))
	SYMS="$SYMS $D/Module.symvers"
	cp "$D/$name.ko" "$OUTM/"
done
echo "build_extra: built $ok, failed $bad; modules: $(ls "$OUTM" | tr '\n' ' ')"
[ "$bad" -eq 0 ]
