#!/bin/bash
# build_display.sh: 构建 OnePlus 13 原厂风格的显示驱动 msm_drm——基于其自有的 Qualcomm
# display techpack（SM8750）及 OnePlus 显示扩展（display-drivers/oplus/SM8750：/dev/oplus_display、
# /sys/kernel/oplus_display、面板亮度/PWM/AOD 模式以及 ColorOS 全屏息屏显示所需的超低功耗 AOD 等）。
# 其 6.6 时代 UAPI（sde_drm.h、色彩 blob 等）与 OnePlus 13 的合成器完全匹配。
#
# build_tp.sh 从 OnePlus 15 开源包构建不含该扩展的 msm_drm（OnePlus 15 源码不适配 OnePlus 13 面板），
# 仅靠 tp_op13_fix.py 的兼容层维持基础显示，作为回退版本；本脚本构建成功时会替换 out/tpmods 中的版本。
#
# 需在 build_vendor.sh 之后运行：显示扩展链接至多个 OnePlus 模块（projectinfo、FPGA notify、
# touch notify、trackpoint），且无其他模块依赖 msm_drm。源码取自 build_vendor.sh 预处理后的
# OnePlus 13 副本（out/vendor/op13/tree，已完成 6.6 -> 6.18 批量适配），再应用显示驱动专属修复和
# 扩展 Kbuild 配置（scripts/disp_op13_fix.py）。依赖的 techpack 头文件（hw_fence、synx 等）复用
# build_tp.sh 的构建目录。日志位于 out/display-log。
set -e
. "$(dirname "$0")/env.sh"
P1=$ROOT/out/vendor/op13
SRC=$P1/tree/vendor/qcom/opensource/display-drivers
TP=$ROOT/src/vendor/qcom/opensource
B=$ROOT/out/display
LOG=$ROOT/out/display-log
OUTM=$ROOT/out/tpmods
rm -rf "$B" "$LOG" && mkdir -p "$B" "$LOG"
: > "$ROOT/out/display.txt"
[ -f "$SRC/msm/Kbuild" ] || { echo "build_display: no OnePlus 13 tree from build_vendor.sh ($SRC)"; exit 1; }
[ -f "$OUTM/msm_drm.ko" ] && [ -f "$ROOT/out/tp-log/display.symvers" ] \
	|| { echo "build_display: build_tp.sh's msm_drm is missing"; exit 1; }
# 与依赖的 techpack 并列摆放，以满足 ../mm-drivers/... 等相对路径包含（与 build_tp.sh 布局一致）
D=$B/display-drivers
cp -r --reflink=auto "$SRC" "$D"
for r in "$TP"/*; do
	[ "$(basename "$r")" = display-drivers ] || ln -sfn "$r" "$B/$(basename "$r")"
done
python3 -I "$ROOT/scripts/disp_op13_fix.py" "$D"
MMINC="$TP/synx-kernel/msm/synx $TP/synx-kernel/include $TP/synx-kernel/include/uapi
       $TP/synx-kernel/include/uapi/synx/media $TP/mm-drivers/hw_fence/include
       $TP/mm-drivers/hfi_core/inc $TP/mm-drivers/msm_ext_display/include
       $TP/mm-drivers/sync_fence/include $TP/securemsm-kernel/hdcp
       $TP/securemsm-kernel $TP/securemsm-kernel/include $TP/securemsm-kernel/include/linux
       $TP/dsp-kernel/include"
EI=; for i in $MMINC; do EI="$EI -I$i"; done
TPCONF=$ROOT/out/tp-autoconf.h
[ -f "$TPCONF" ] || soc_autoconf "$TPCONF" techpacks
# 收集模块符号表（方式同 build_walt.sh），但排除 OnePlus 15 msm_drm 的符号表以避免重复导出，
# 同时不传入内核自身的 Module.symvers（modpost 会自行读取）
SYMS="$S/Module.symvers $(ls "$ROOT"/out/tp-log/*.symvers 2>/dev/null | grep -v '/display\.symvers$' | tr '\n' ' ') \
$(find "$ROOT/out/vendor" "$ROOT/out/oplus" "$ROOT/out/extra" -name Module.symvers 2>/dev/null | tr '\n' ' ')"
start=$(date +%s)
set +e
# 使用 build_vendor.sh 为本树准备的 OnePlus 头文件目录（<soc/oplus/...>）
# shellcheck disable=SC2086
"${KMAKE[@]}" M="$D" modules -j"$J" KERNEL_SRC="$C" KERNEL_ROOT="$C" \
	CONFIG_ARCH_SUN=y KBUILD_EXTRA_SYMBOLS="$SYMS" \
	NOSTDINC_FLAGS="-nostdinc -I$P1/inc -I$S/include -I$S/include/uapi$EI" \
	KCFLAGS="-Wno-error -include $TPCONF" DISPLAY_ROOT="$D" CONFIG_DRM_MSM=m > "$LOG/display.log" 2>&1
rc=$?
set -e
ko=$D/msm/msm_drm.ko
if [ $rc -ne 0 ] || [ ! -f "$ko" ]; then
	echo "build_display: msm_drm (OnePlus 13, with OnePlus' extension): FAILED (make exit $rc); the OnePlus 15's stays"
	grep -E ': (fatal )?error: |^ERROR: modpost|No rule to make target' "$LOG/display.log" \
		| sed -E "s|$D/||" | awk -F: '!seen[$1$2]++' | head -40 || true
	echo op15 > "$ROOT/out/display.txt"
	exit 1
fi
cp "$OUTM/msm_drm.ko" "$LOG/msm_drm-op15.ko"
cp "$ROOT/out/tp-log/display.symvers" "$LOG/display-op15.symvers"
cp "$ko" "$OUTM/msm_drm.ko"
cp "$D/Module.symvers" "$ROOT/out/tp-log/display.symvers"
echo op13 > "$ROOT/out/display.txt"
echo "build_display: msm_drm (OnePlus 13, with OnePlus' extension): built in $(( $(date +%s) - start )) s ($(grep -c ' warning: ' "$LOG/display.log") warnings); the OnePlus 15's set aside"
