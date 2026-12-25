#!/bin/bash
# build_ak3.sh: 将 boot-full.img 中的内核打包为 out/boot/AnyKernel3-pad2p.zip
# （参照 Shaosu 方案，JlANBA/op13_kernel_6.18 scripts/build_ak3.sh）。
#
# 直接刷入 boot-full.img 会覆盖整个 boot 分区（含 AVB footer），而 bootloader 会把 footer 中的
# 安全补丁级别上报给 keystore，固定补丁级别无法适配所有 ROM（见 device/op13/stock/avb-boot.txt）。
# AnyKernel3 刷机包则从平板自身 boot 分区解包、替换内核并重新打包回写（split_boot / flash_boot、
# magiskboot repack）：完整保留 ROM 原有的头部与 AVB footer，确保补丁级别始终与 ROM 一致，且回退
# 原厂 boot 只需普通刷回。内核所需的全部内容都已内嵌在 Image 中：驱动层（内置 initramfs）与
# 命令行（CONFIG_CMDLINE，见 scripts/build_bootimg.sh）。KernelSU LKM 独立分发，不由此包安装。
#
# 使用 osm0sis 的 AnyKernel3（src/AnyKernel3，master 分支脚本）搭配 arm64 工具集
# （src/AnyKernel3-arm64，arm64-tools 分支；master 默认附带 32 位 ARM 工具，纯 64 位 CPU 无法运行）。
# 可通过 scripts/test_ak3.sh 在模拟 boot 分区上验证该刷机包。
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
B=$ROOT/out/boot
FULL=$B/boot-full.img
AK=$ROOT/src/AnyKernel3
AK64=$ROOT/src/AnyKernel3-arm64
OUT=$B/AnyKernel3-pad2p.zip
[ -f "$FULL" ] || { echo "build_ak3: no $FULL (scripts/build_bootimg.sh)"; exit 1; }
[ -f "$AK/tools/ak3-core.sh" ] && [ -f "$AK/META-INF/com/google/android/update-binary" ] \
	|| { echo "build_ak3: $AK missing (scripts/fetch.sh)"; exit 1; }
[ -f "$AK64/magiskboot" ] || { echo "build_ak3: $AK64 missing (scripts/fetch.sh)"; exit 1; }
# 从 arm64-tools 分支最新提交信息（"tools: update magisk utils to vX"）提取 Magisk 工具版本
v64=$(git -C "$AK64" log -1 --format=%s 2>/dev/null | sed -n 's/.*magisk utils to \(v[^ ]*\).*/\1/p')

ST=$B/ak3-stage
rm -rf "$ST" && mkdir -p "$ST/unpack" "$ST/zip/tools"
python3 "$ROOT/src/mkbootimg/unpack_bootimg.py" --boot_img "$FULL" --out "$ST/unpack" > /dev/null
K=$ST/unpack/kernel
[ -s "$K" ] || { echo "build_ak3: no kernel in $FULL"; exit 1; }
REL=$(grep -aom1 'Linux version 6\.18\.[^ ]*' "$K" | cut -d' ' -f3)
[ -n "$REL" ] || { echo "build_ak3: $FULL's kernel is not a 6.18 one"; exit 1; }

Z=$ST/zip
cp -a "$AK/META-INF" "$AK/LICENSE" "$Z/"
cp "$AK/tools/ak3-core.sh" "$Z/tools/"
for t in busybox magiskboot magiskpolicy fec httools_static lptools_static snapshotupdater_static; do
	f=$AK64/$t
	[ -f "$f" ] || { echo "build_ak3: no arm64 $t"; exit 1; }
	# 校验 ELF 头：64 位、小端序、e_machine 为 0xb7（AArch64）
	[ "$(od -An -tx1 -N5 "$f" | tr -d ' \n')" = 7f454c4602 ] && [ "$(od -An -tx1 -j18 -N2 "$f" | tr -d ' \n')" = b700 ] \
		|| { echo "build_ak3: $t is not an arm64 binary"; exit 1; }
	cp "$f" "$Z/tools/$t"
done
chmod 755 "$Z/tools/"*
cp "$K" "$Z/Image"

cat > "$Z/anykernel.sh" <<EOF
### AnyKernel3 Ramdisk Mod Script
## osm0sis @ xda-developers
## palazik/op13_kernel_6.18 (scripts/build_ak3.sh), after Shaosu's (JlANBA/op13_kernel_6.18)

### AnyKernel setup
# global properties
properties() { '
kernel.string=OnePlus Pad 2 Pro (OPD2413) - Linux $REL
do.devicecheck=0
do.modules=0
do.systemless=1
do.cleanup=1
do.cleanuponabort=0
device.name1=OPD2413
device.name2=erhai
supported.versions=
supported.patchlevels=
supported.vendorpatchlevels=
'; } # end properties

### AnyKernel install
## boot shell variables
BLOCK=boot;
IS_SLOT_DEVICE=1;
RAMDISK_COMPRESSION=auto;
PATCH_VBMETA_FLAG=auto;

# import functions/variables and setup patching - see for reference (DO NOT REMOVE)
. tools/ak3-core.sh;

# Stock ROMs may expose OPD2413 only as a model. AK3's generic check
# compares device names only, so check both here before reading boot.
pad2p=
for prop in ro.product.model ro.product.vendor.model ro.product.odm.model ro.product.device ro.product.vendor.device ro.build.product; do
  case "\$(getprop "\$prop" 2>/dev/null)" in
    OPD2413|erhai) pad2p=1; break ;;
  esac
done
[ "\$pad2p" = 1 ] || abort "OnePlus Pad 2 Pro (OPD2413) required.";
case "\$(getprop ro.soc.model 2>/dev/null)" in
  ""|SM8750|SM8750P) ;;
  *) abort "Unexpected SoC for OPD2413." ;;
esac

# boot install: GKI's boot has only a kernel (the ramdisk is init_boot's). The tablet's own header and
# AVB footer (its security patch level) stay; the kernel carries its driver layer and command line
split_boot;
# the boot it replaces, while it is still a stock one: to go back with (not a 6.18 test build's)
if ! grep -q 'Linux version 6\.18\.' \$BOOTIMG 2>/dev/null; then
	for d in /sdcard/Download /data/media/0/Download; do
		if [ -d \$d ] && cp -f \$BOOTIMG \$d/boot-stock\$SLOT.img 2>/dev/null; then
			ui_print "Stock boot saved: \$d/boot-stock\$SLOT.img";
			break;
		fi;
	done;
fi;
flash_boot;
## end boot install
EOF

rm -f "$OUT"
(cd "$Z" && zip -r9 -q -X "$OUT" .)
echo "build_ak3: $(basename "$OUT") $(stat -c %s "$OUT") bytes, Linux $REL, AnyKernel3 $(git -C "$AK" rev-parse --short HEAD 2>/dev/null || echo ?), arm64 tools $(git -C "$AK64" rev-parse --short HEAD 2>/dev/null || echo ?) (Magisk ${v64:-?})"
