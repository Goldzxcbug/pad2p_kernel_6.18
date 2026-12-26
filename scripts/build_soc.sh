#!/bin/bash
# build_soc.sh: 为 sun 平台构建 SoC 仓库模块（configs/sun_perf.bzl + 本移植的覆写配置），
# 参照参考移植 k618_soc_build.sh（kalama）的方式，以 out/gki 为基底进行树外编译：
# 在内核 .config 之上用 Kconfig 评估配置字典，再生成 Kbuild。
#
# 构建范围：按设备原厂加载列表筛选（scripts/soc_select.py）。若有模块编译失败或被 modpost 拒绝，
# 则连同依赖它的模块一并剔除后重新构建，最多迭代 10 轮——否则单处错误会阻断所有模块的 modpost。
# 被剔除的模块记录在 out/soc-dropped.txt，最后一轮日志保存在 out/soc-build.log。
set -e
. "$(dirname "$0")/env.sh"
KC=$ROOT/out/soc-kconfig
LOG=$ROOT/out/soc-build.log
[ -f "$O/Module.symvers" ] || { echo "build_soc: build the kernel first (scripts/build_gki.sh)"; exit 1; }
# 每次从已提交的干净树开始重新应用 6.12 -> 6.18 修复
git -C "$S" checkout -q -- .
git -C "$S" apply "$ROOT/scripts/supervooc-wcd-usbss.patch"
python3 -I "$REF/k618_fix618.py" "$S"
python3 -I "$ROOT/scripts/soc_fix.py" "$S" "$C"
cp "$ROOT/configs/op13_overrides.bzl" "$S/configs/"
# bwmon 的 GEAS 部分（configs/op13_overrides.bzl）需包含 <linux/bwmon_geas.h>，该头文件仅在 OnePlus
# 内核树中存在而 SoC 仓库缺失：此处链接 OnePlus 13 代码树中的 GEAS 头文件（与 OnePlus 15 相同）
ln -sfn "$ROOT/src/mods8750/vendor/oplus/kernel/cpu/geas/system/bwmon_geas.h" "$S/include/linux/bwmon_geas.h"
# msm_geni_serial 的 Pogo Pin 键盘 hook（scripts/soc_fix.py）需包含 <linux/pogo_common.h>
ln -sfn "$ROOT/src/mods8750/vendor/oplus/kernel/device_info/pogo_keyboard/pogo_common.h" "$S/include/linux/pogo_common.h"
CFG=configs/sun_perf.bzl,op13_overrides.bzl
mkdir -p "$S/gen" "$KC"
python3 -I "$REF/k618_soc_kbuild.py" copies "$S" "$C"
# 将 SoC 仓库的 Kconfig 合并为单一文件（剔除未开源的 OnePlus 电源 Kconfig）
grep -v 'drivers/power/oplus/Kconfig' "$S/Kconfig.msm" > "$S/gen/Kconfig.msm"
KCONFIG_EXT_PREFIX=$S/ "$S/flatten_kconfig.sh" "$S/gen/Kconfig.msm" > "$S/gen/Kconfig.ext"
python3 -I "$REF/k618_soc_kbuild.py" fragment "$S" "$S/$CFG" > "$S/gen/fragment.config"
# 参考脚本生成的 fragment 会关闭所有 OPLUS 选项（参考移植不含 OnePlus 代码）；而本移植覆写配置中
# 启用的 OPLUS 选项在 SoC 代码树中存在实际代码（qcom_stats、smp2p、clk-debug、debug-regulator，
# oplus_rpmh_statics 和 oplus_standby_netlink 会链接它们）：追加到末尾以覆盖前者
python3 -I - "$ROOT/configs/op13_overrides.bzl" >> "$S/gen/fragment.config" <<'PY'
import sys
env = {}
exec(open(sys.argv[1]).read(), env)
for k, v in sorted(env["op13_overrides_config"].items()):
	if "OPLUS" in k and v != "n":
		print(f"{k}={v}")
PY
# 为设备需要但 sun_perf 未启用的模块补充 =m（依赖未满足的选项 Kconfig 会自动保持关闭）。
# 这些新增模块记录在 out/soc-forced.txt 供 build_bootimg.sh 使用（基础 boot.img 默认不加载它们）
python3 -I "$ROOT/scripts/soc_select.py" wantopts "$S" "$ROOT/device/op13/stock" "$ROOT/out/gki-staging" \
	> "$ROOT/out/soc-wantopts.txt"
cp "$S/gen/fragment.config" "$S/gen/fragment-sun_perf.config"
# 跳过本移植覆写配置中刻意关闭的选项（具体原因见 configs/op13_overrides.bzl）
while read -r opt; do
	grep -qE "\"$opt\": *\"n\"" "$ROOT/configs/op13_overrides.bzl" && continue
	grep -qE "^$opt=[ym]" "$S/gen/fragment-sun_perf.config" || echo "$opt=m"
done < "$ROOT/out/soc-wantopts.txt" > "$ROOT/out/soc-forced-opts.txt"
cat "$ROOT/out/soc-forced-opts.txt" >> "$S/gen/fragment.config"
echo "build_soc: $(grep -c . "$ROOT/out/soc-forced-opts.txt") options the phone's modules need set to m beyond sun_perf"
ok=
for try in $(seq 1 40); do
	cat "$O/.config" "$S/gen/fragment.config" > "$KC/.config"
	make -C "$C" O="$KC" ARCH=arm64 LLVM=1 LLVM_IAS=1 KCONFIG_EXT_PREFIX="$S/gen/" \
		olddefconfig > "$ROOT/out/soc-kconfig.log" 2>&1 && { ok=1; break; }
	# 打破 SoC Kconfig 与内核自身 Kconfig 之间的循环依赖（移除 SoC 侧依赖边）
	python3 -I "$REF/k618_kconfig_fix.py" "$S/gen/Kconfig.ext" "$ROOT/out/soc-kconfig.log" \
		|| { tail -20 "$ROOT/out/soc-kconfig.log"; exit 1; }
done
[ -n "$ok" ] || { echo "build_soc: kconfig still failing after $try tries"; exit 1; }
# OP13_STRICT_GKI=1 时由 ACK 原生接管 HWMON 与 CoreSight：派生一份仅供 SoC 模块筛选与
# k618_soc_kbuild 使用的配置副本，过滤厂商的 CONFIG_HWMON / CONFIG_CORESIGHT* 赋值。
# 这样无需改动 ref_8550，可彻底避免 k618_soc_kbuild 通过 qti_amoled_ecm 依赖链把厂商
# hwmon.ko 递归拉回，同时完全保留 qti_amoled_ecm 与其他全部 SoC 驱动。
SOC_CFG=$KC/.config.soc
if [ "$OP13_STRICT_GKI" = 1 ]; then
	grep -vE '^CONFIG_(HWMON|CORESIGHT([A-Z0-9_]*))=[ym]$' "$KC/.config" > "$SOC_CFG"
else
	cp "$KC/.config" "$SOC_CFG"
fi
DROP=$ROOT/out/soc-dropped.txt
: > "$DROP"
for round in $(seq 1 10); do
	python3 -I "$ROOT/scripts/soc_select.py" select "$S" "$SOC_CFG" "$O/.config" "$ROOT/device/op13/stock" \
		"$ROOT/out/gki-staging" "$DROP" > "$ROOT/out/soc-selected.txt"
	# shellcheck disable=SC2046
	python3 -I "$REF/k618_soc_kbuild.py" kbuild "$S" "$SOC_CFG" "$O/.config" $(cat "$ROOT/out/soc-selected.txt")
	find "$S" \( -name '*.ko' -o -name '*.mod.o' -o -name '*.mod.c' -o -name '.*.mod.o.cmd' -o -name '.*.ko.cmd' \) -delete
	start=$(date +%s)
	set +e
	"${KMAKE[@]}" M="$S" -k -j"$J" modules > "$LOG" 2>&1
	rc=$?
	set -e
	echo "build_soc: round $round: make exit $rc in $(( $(date +%s) - start )) s; modules built: \
$(find "$S" -name '*.ko' | wc -l) of $(grep -c '^obj-m' "$S/Kbuild")"
	[ $rc -eq 0 ] && break
	grep -E ': (fatal )?error: ' "$LOG" | sed -E "s|$S/||" | awk -F: '!seen[$1]++' | head -20 || true
	grep -E '^ERROR: modpost' "$LOG" | head -10 || true
	python3 -I "$ROOT/scripts/soc_select.py" owners "$S" "$LOG" > "$ROOT/out/soc-owners.txt"
	new=$(grep -vxF -f "$DROP" "$ROOT/out/soc-owners.txt" || true)
	[ -n "$new" ] || { echo "build_soc: errors that belong to no module; stopping"; break; }
	echo "build_soc: dropping: $(echo $new)"
	echo "$new" >> "$DROP"
done
# 记录仅因上述强制选项而构建的模块
python3 -I "$ROOT/scripts/soc_select.py" forced "$S" "$ROOT/out/soc-forced-opts.txt" > "$ROOT/out/soc-forced-mods.txt"
cut -f2 "$ROOT/out/soc-forced-mods.txt" > "$ROOT/out/soc-forced.txt"
# 若仍失败，则回退为不含额外强制模块的原始 sun_perf 集合再试一次，确保后续 boot 镜像可继续构建
if [ $rc -ne 0 ] && [ -s "$ROOT/out/soc-forced-mods.txt" ]; then
	echo "build_soc: still failing; once more without the modules beyond sun_perf"
	cut -f1 "$ROOT/out/soc-forced-mods.txt" >> "$DROP"
	python3 -I "$ROOT/scripts/soc_select.py" select "$S" "$SOC_CFG" "$O/.config" "$ROOT/device/op13/stock" \
		"$ROOT/out/gki-staging" "$DROP" > "$ROOT/out/soc-selected.txt"
	# shellcheck disable=SC2046
	python3 -I "$REF/k618_soc_kbuild.py" kbuild "$S" "$SOC_CFG" "$O/.config" $(cat "$ROOT/out/soc-selected.txt")
	find "$S" \( -name '*.ko' -o -name '*.mod.o' -o -name '*.mod.c' -o -name '.*.mod.o.cmd' -o -name '.*.ko.cmd' \) -delete
	set +e
	"${KMAKE[@]}" M="$S" -k -j"$J" modules > "$LOG" 2>&1
	rc=$?
	set -e
	echo "build_soc: fallback round: make exit $rc, modules built: $(find "$S" -name '*.ko' | wc -l)"
	: > "$ROOT/out/soc-forced.txt"
fi
echo "build_soc: dropped $(grep -c . "$DROP") modules: $(cat "$DROP" | xargs -n1 basename 2> /dev/null | tr '\n' ' ')"
if [ "$rc" = 0 ] && [ "$OP13_STRICT_GKI" = 1 ]; then
	bash "$ROOT/scripts/build_coresight.sh" || exit 1
fi
exit $rc
