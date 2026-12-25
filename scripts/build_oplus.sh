#!/bin/bash
# build_oplus.sh: 从 OnePlus 13 SM8750 源码（src/mods8750/vendor/oplus/kernel/boot 及调制解调器特性模块）
# 以 out/gki 和 SoC 构建产物为基底，树外编译一阶段启动模块：
# 启动参数解析（oplusboot、ftm mode、charger present、build variant、CDT）、启动模式、
# 项目信息（/proc/oplusVersion）和 bootloader 日志。各模块组复制到 out/oplus 中构建，
# 产物收集至 out/oplusmods，日志位于 out/oplus-log。
set -e
. "$(dirname "$0")/env.sh"
SRC=$ROOT/src/mods8750/vendor/oplus/kernel/boot
W=$ROOT/out/oplus
OUTM=$ROOT/out/oplusmods
LOG=$ROOT/out/oplus-log
[ -f "$S/Module.symvers" ] || { echo "build_oplus: build the SoC modules first"; exit 1; }
rm -rf "$W" "$OUTM" && mkdir -p "$W/inc/soc/oplus" "$OUTM" "$LOG"
# 强制引入 SoC 配置，与 techpack 保持一致（见 env.sh：否则 SoC 头文件会用内联桩替代真实调用）
CONF=$W/soc-autoconf.h
soc_autoconf "$CONF"
# 按 OnePlus 内核树原有路径映射 OnePlus 头文件
ln -s "$SRC/include" "$W/inc/soc/oplus/boot"
ln -s "$SRC/include" "$W/inc/soc/oplus/system"
# 从 OnePlus 13 代码树覆写 SoC 仓库指向 OnePlus 目录的其余头文件软链接（见 env.sh）
oplus_overlay "$W/inc" "$ROOT/src/mods8750/vendor/oplus"

# 名称 | 目录 | make 变量 | 额外编译参数
SETS=(
	"cmdline_parser|cmdline_parser|CONFIG_OPLUS_FEATURE_OPLUSBOOT=m CONFIG_OPLUS_FEATURE_FTMMODE=m CONFIG_OPLUS_FEATURE_CHARGERPRESENT=m CONFIG_OPLUS_FEATURE_BUILDVARIANT=m CONFIG_OPLUS_FEATURE_CDT=m"
	"bootmode|bootmode|CONFIG_OPLUS_FEATURE_BOOTMODE=m"
	# 原厂模块上报 SM8750 / QCOM
	"projectinfo|oplus_projectinfo|CONFIG_OPLUS_SYSTEM_KERNEL_QCOM=y CONFIG_OPLUS_FEATURE_OPROJECT=m OPLUS_VND_BUILD_PLATFORM=SM8750 OPLUS_VND_BUILD_CHIPSET_COMPANY=QCOM|-DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM=1"
	"bootloader_log|bootloader_log|CONFIG_OPLUS_FEATURE_BOOTLOADER_LOG=m"
	# /proc/oplusManifest/network_manifest 是 /odm/etc/vintf/manifest/network_manifest.xml 的软链接目标：
	# 缺少该节点时 servicemanager 无法读取设备 manifest，导致所有 HAL 无法注册（test-21）。
	# 原厂模块启用了 CONFIG_OPLUS_SYSTEM_KERNEL_QCOM（smem）且未启用 SIMCARDNUM。
	"mdmfeature|$ROOT/src/mods8750/vendor/oplus/hardware/radio/kernel/mdmfeature|CONFIG_OPLUS_FEATURE_MDMFEATURE=m|-DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM=1 -I$W/mdmfeature"
)
SYMS=$S/Module.symvers
ok=0; bad=0
for entry in "${SETS[@]}"; do
	IFS='|' read -r name dir vars defs <<< "$entry"
	case $dir in /*) ;; *) dir=$SRC/$dir ;; esac	# kernel/boot 之外的模块组使用绝对路径
	cp -r --reflink=auto "$dir" "$W/$name"
	# 先执行参考移植的 6.12 -> 6.18 API 批量迁移，再应用本移植的专属修复
	python3 -I "$REF/k618_fix618.py" "$W/$name" | grep -v 'k618_fix618: 0 files changed' || true
	python3 -I "$ROOT/scripts/oplus_fix.py" "$W/$name"
	set +e
	# shellcheck disable=SC2086
	"${KMAKE[@]}" M="$W/$name" modules -j"$J" KBUILD_EXTRA_SYMBOLS="$SYMS" \
		NOSTDINC_FLAGS="-nostdinc -I$W/inc -I$S/include" KCFLAGS="-Wno-error -include $CONF $defs" $vars > "$LOG/$name.log" 2>&1
	rc=$?
	set -e
	echo "build_oplus: $name: make exit $rc, $(find "$W/$name" -name '*.ko' | wc -l) modules"
	if [ $rc -ne 0 ]; then
		bad=$((bad + 1))
		grep -E ': (fatal )?error: |^ERROR: modpost' "$LOG/$name.log" | sed -E "s|$W/||" | head -8 || true
		continue
	fi
	# 调用 smem 的源码必须实际导入 qcom_smem_get 符号：命中内联桩会导致 test-31 崩溃
	stub=
	for ko in $(find "$W/$name" -name '*.ko'); do
		grep -rqs 'qcom_smem_get' "$W/$name" --include='*.c' || break
		llvm-nm -u "$ko" | grep -q qcom_smem_get || stub="$stub $(basename "$ko")"
	done
	if [ -n "$stub" ]; then
		echo "build_oplus: $name: built against the smem stub:$stub"
		bad=$((bad + 1))
		continue
	fi
	ok=$((ok + 1))
	[ -f "$W/$name/Module.symvers" ] && SYMS="$SYMS $W/$name/Module.symvers"
	find "$W/$name" -name '*.ko' -exec cp {} "$OUTM/" \;
done
echo "build_oplus: built $ok, failed $bad; modules: $(ls "$OUTM" | tr '\n' ' ')"
[ "$bad" -eq 0 ]
