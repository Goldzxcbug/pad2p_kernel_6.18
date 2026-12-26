#!/bin/bash
# build_bootimg.sh: 打包 out/boot/boot-full.img（含 AVB hash footer）及 out/boot/full/ 下
# 对应的符号与校验产物。
#
# 6.18 模块层（/lib/modules + /k618_umh）作为内置 initramfs 编入内核，并在 bootloader 提供的
# vendor_boot/init_boot ramdisk 之后解压（initramfs_last），在保持原厂设备树与 ramdisk 不变的
# 前提下替换原厂 6.6 模块。
set -e
. "$(dirname "$0")/env.sh"

B=$ROOT/out/boot
T=$B/stage
ST=$ROOT/device/op13/stock
REL=$(cat "$O/include/config/kernel.release")

RAMOOPS="printk.devkmsg=on log_buf_len=16M op13_ramoops=0x240000@0x880000000 ramoops.mem_address=0x880000000 ramoops.mem_size=0x240000 ramoops.console_size=0x40000 ramoops.pmsg_size=0x200000 ramoops.record_size=0 ramoops.ftrace_size=0 ramoops.mem_type=0 ramoops.ecc=0 loglevel=7 ramoops.console_pin=98304"
if [ "$OP13_STRICT_GKI" = 1 ]; then
	# OP13_STRICT_GKI=1：恢复 Google 官方默认硬化与调度启动参数（Hardened Usercopy、Panic on Oops、
	# Proxy Execution 默认启用、KFENCE=500ms、DAMON、全部 CPU 勘误与 abi.stg 100% KMI CRC）。
	# 仅保留纯 boot 镜像移植必需的 op13_modload_tolerate=1（防止二阶段加载原厂 6.6 /vendor_dlkm 返回 -ENOEXEC 阻塞启动），
	# 可通过 OP13_PROXY_EXEC=0 / OP13_MODLOAD_TOLERATE=0 覆盖。
	BASE="panic=5 initcall_blacklist=qcom_geni_serial_init android_arch_task_struct_size=1024 erofs.reserved_pages=64 restrict_cma_redirect=false sysctl.kernel.sched_util_clamp_min_rt_default=0 fw_devlink=on"
	[ "${OP13_PROXY_EXEC:-1}" = 0 ] && BASE="$BASE sched_proxy_exec=0"
	[ "$OP13_LOGGER" = 1 ] && BASE="$BASE $RAMOOPS"
	FULL="driver_async_probe=synaptics_tcm_spi,synaptics_tcm_hbp oplus_bsp_synaptics_tcm2.async_probe=1 msm_drm.k618_bl_level=1433 $BASE"
	[ "${OP13_MODLOAD_TOLERATE:-1}" = 0 ] || FULL="op13_modload_tolerate=1 $FULL"
else
	BASE="sysctl.kernel.panic_on_oops=0 panic=5 initcall_blacklist=qcom_geni_serial_init android_arch_task_struct_size=1024 erofs.reserved_pages=64 restrict_cma_redirect=false sysctl.kernel.sched_util_clamp_min_rt_default=0 fw_devlink=on"
	[ "${OP13_PROXY_EXEC:-1}" = 0 ] && BASE="$BASE sched_proxy_exec=0"
	if [ "$OP13_BACKPORTS" = 1 ]; then
		BASE="$BASE kasan=off hardened_usercopy=off"
	fi
	[ "$OP13_LOGGER" = 1 ] && BASE="$BASE $RAMOOPS"
	FULL="op13_modload_tolerate=1 driver_async_probe=synaptics_tcm_spi,synaptics_tcm_hbp oplus_bsp_synaptics_tcm2.async_probe=1 msm_drm.k618_bl_level=1433 $BASE"
fi
[ "$OP13_LOGGER" = 1 ] && FULL="op13_deadline=60 op13_hold_reboot=1 $FULL panic=0"
CMDLINE=${CMDLINE:-$FULL}

echo "build_bootimg: rel=$REL, strict_gki=$([ "$OP13_STRICT_GKI" = 1 ] && echo on || echo off), logger=$([ "$OP13_LOGGER" = 1 ] && echo on || echo off), hmbird=$([ "$OP13_HMBIRD" = 1 ] && echo on || echo off), bbr3=$OP13_BBR3, adios=$OP13_ADIOS, autofdo=$OP13_AUTOFDO, backports=$OP13_BACKPORTS, memcomp=$OP13_MEMCOMP"
[ -f "$O/Module.symvers" ] || { echo "build_bootimg: build the kernel first"; exit 1; }
[ -f "$S/Module.symvers" ] && [ "$(find "$S" -name '*.ko' | wc -l)" -ge 50 ] \
	|| { echo "build_bootimg: the SoC modules are missing (see the SoC build): no image"; exit 1; }

# 仅清理生成的产物，保留本地备份以及经过内容校验的 AVB 工具缓存。
rm -rf "$T" "$B"/{helpers,full,ak3-stage}
rm -f "$B"/{boot-full.img,boot-full.img.avb.txt,AnyKernel3-pad2p.zip,vendor-dropped.txt}
mkdir -p "$T/rd/lib/modules" "$T/mods/lib/modules/$REL/kernel" "$B/helpers" "$B/full"

# 编译批量加载模块（k618_load.ko）及静态辅助程序（/k618_umh）。
cp "$ROOT/modules/k618_load.c" "$B/helpers/"
echo "obj-m += k618_load.o" > "$B/helpers/Kbuild"
"${KMAKE[@]}" M="$B/helpers" modules > "$B/helpers/build.log" 2>&1 || { tail -20 "$B/helpers/build.log"; exit 1; }
clang --target=aarch64-linux-gnu -O2 -nostdlib -static -ffreestanding -fno-stack-protector \
	-fuse-ld=lld -Wl,--build-id=none -s -o "$T/rd/k618_umh" "$ROOT/modules/k618_umh.c"
chmod 755 "$T/rd/k618_umh"

# 裁剪调试信息并使用本次内核构建生成的临时签名密钥为 vendor 模块签名（自动匹配 CONFIG_MODULE_SIG_HASH）。
K=$T/mods/lib/modules/$REL/kernel
SIG_HASH=$(awk -F'"' '/^CONFIG_MODULE_SIG_HASH=/{print $2; exit}' "$O/.config")
SIG_HASH=${SIG_HASH:-sha256}
SIGN() { "$O/scripts/sign-file" "$SIG_HASH" "$O/certs/signing_key.pem" "$O/certs/signing_key.x509" "$1"; }
TRACE_SRCS=()
if [ "$OP13_STRICT_GKI" = 1 ]; then
	for m in "${SUN_TRACE_MODULES[@]}"; do
		src="$ROOT/out/coresight/modules/$m.ko"
		[ -s "$src" ] || { echo "build_bootimg: missing $src"; exit 1; }
		TRACE_SRCS+=("$src")
	done
fi
for f in "${TRACE_SRCS[@]}" $(find "$S" -name '*.ko') "$ROOT"/out/tpmods/*.ko "$ROOT"/out/oplusmods/*.ko "$ROOT"/out/extramods/*.ko "$ROOT"/out/vendormods/*.ko "$ROOT"/out/waltmods/*.ko "$B"/helpers/*.ko; do
	[ -f "$f" ] || continue
	llvm-strip --strip-debug -o "$K/$(basename "$f")" "$f"
	SIGN "$K/$(basename "$f")"
done

# 移除冲突或排除的模块（除非 OP13_LOGGER=1 已启用内置 ramoops，否则保留 qcom_dynamic_ramoops）。
DROP="qcom-pm8008-regulator qcom-dload-mode governor_msm_adreno_tz governor_gpubw_mon $(mods_drop)"
[ "$OP13_LOGGER" = 1 ] && DROP="$DROP qcom_dynamic_ramoops"
for d in $DROP; do rm -f "$K/$d.ko"; done

# 检查启动/显示/加密/USB 必需的核心模块。
for m in smcinvoke_dlkm qseecom_dlkm si_core_module mem_object msm_drm msm_kgsl qcom_ice ufshcd-crypto-qti oplus_mdmfeature \
	dwc3-msm usb_f_gsi; do
	[ -f "$K/$m.ko" ] || { echo "build_bootimg: $m.ko is missing (see its build log): no image"; exit 1; }
done

vendor_n=$(ls "$K" | wc -l)
canon() { basename "$1" .ko | tr '-' '_'; }
declare -A HAVE
for d in $DROP; do HAVE[${d//-/_}]=1; done
for f in "$K"/*.ko; do HAVE[$(canon "$f")]=1; done
gki_n=0
while read -r f; do
	[ -n "${HAVE[$(canon "$f")]}" ] && continue
	cp "$f" "$K/" && gki_n=$((gki_n + 1))
done < <(find "$ROOT/out/gki-staging" -name '*.ko')
echo "build_bootimg: $vendor_n vendor modules, $gki_n of the kernel's own"

cp "$O/modules.builtin" "$O/modules.builtin.modinfo" "$T/mods/lib/modules/$REL/"
NEW=$B/vendormods.list
cat "$ROOT/out/vendormods.list" "$ROOT/out/waltmods.list" "$ROOT/out/soc-forced.txt" 2>/dev/null | sort -u > "$NEW" || : > "$NEW"

# 执行 depmod、mklists 及完整符号版本 CRC 校验（仅剔除符号不匹配的新增 vendor 驱动）。
for try in 1 2 3 4; do
	rm -rf "$T/rd/lib/modules" && mkdir -p "$T/rd/lib/modules"
	depmod -b "$T/mods" -F "$O/System.map" -e "$REL" 2> "$B/depmod.err" || true
	grep -v 'could not open modules.\(builtin\|order\)' "$B/depmod.err" | head -20 || true
	M=$T/mods/lib/modules/$REL
	cp "$K"/*.ko "$T/rd/lib/modules/"
	sed -e 's|kernel/|/lib/modules/|g' "$M/modules.dep" > "$T/rd/lib/modules/modules.dep"
	cp "$M/modules.alias" "$M/modules.softdep" "$M/modules.builtin" "$M/modules.builtin.modinfo" "$T/rd/lib/modules/"
	python3 -I "$ROOT/scripts/mklists.py" "$T/rd/lib/modules" "$ST" "$B/full" "$NEW"
	set +e
	python3 -I "$REF/k618_stage_crc.py" "$O/Module.symvers" "$T/rd/lib/modules" > "$B/crc.txt"
	rc=$?
	set -e
	tail -12 "$B/crc.txt"
	[ $rc = 0 ] && break
	bad=$(grep -v '^k618_stage_crc:' "$B/crc.txt" | grep -oE '^[^ :]+:' | tr -d ':' | sort -u)
	drop=
	for m in $bad; do
		grep -qx "$m" "$NEW" || { echo "build_bootimg: symbol versions differ (above): no image"; exit 1; }
		drop="$drop $m"
	done
	while :; do
		more=$(for d in $drop; do grep -E "[ /]$d\.ko( |\$)" "$M/modules.dep" | cut -d: -f1; done | xargs -r -n1 basename | sed 's/\.ko$//' | sort -u)
		new=$(comm -13 <(echo "$drop" | tr ' ' '\n' | sort -u) <(echo "$more" | sort -u))
		[ -z "$new" ] && break
		drop="$drop $new"
	done
	echo "build_bootimg: new drivers left out for their symbol versions:$drop" | tee -a "$B/vendor-dropped.txt"
	for d in $drop; do rm -f "$K/$d.ko"; done
	[ $try = 4 ] && { echo "build_bootimg: symbol versions still differ: no image"; exit 1; }
done

# CRC 过滤后确认 OPD2413 平板必需驱动均存在。
for m in qca_cld3_peach_v2 oplus_bsp_pogo_keyboard oplus_bsp_mm_osvelte qcom_pm8008-regulator; do
	[ -s "$K/$m.ko" ] || { echo "build_bootimg: missing OPD2413 driver $m.ko"; exit 1; }
done

# 校验 HMBird II 契约（与 CONFIG_SCHED_CLASS_EXT 解耦，后者为保持 GKI ABI 始终为 y）。
build_id() { llvm-readelf -n "$1" | awk '/Build ID:/ {print $3}'; }
if [ "$OP13_STRICT_GKI" = 1 ]; then
	python3 -I "$ROOT/scripts/coresight/check.py" "$T/rd/lib/modules" "$ST"
	FUNNEL_SRC=$(find "$ROOT/out/gki-staging" -name 'coresight-funnel.ko' | head -n1)
	[ -n "$FUNNEL_SRC" ] && [ -f "$FUNNEL_SRC" ] \
		|| { echo "build_bootimg: strict GKI requires ACK coresight-funnel.ko in out/gki-staging" >&2; exit 1; }
else
	FUNNEL_SRC="$S/coresight-funnel.ko"
fi
BUILD_ID_SRCS=(
	"${TRACE_SRCS[@]}"
	"$FUNNEL_SRC"
	"$ROOT/out/vendormods/"{oplus_chg_v2,ufcs_class,qca_cld3_peach_v2,oplus_bsp_pogo_keyboard,oplus_bsp_mm_osvelte,oplus_audio_aw882xx}.ko
)
if [ "$OP13_HMBIRD" = 1 ]; then
	BUILD_ID_SRCS+=("$ROOT/out/waltmods/oplus_bsp_sched_ext.ko")
else
	for p in "$K/oplus_bsp_sched_ext.ko" "$T/rd/lib/modules/oplus_bsp_sched_ext.ko"; do
		[ ! -e "$p" ] || { echo "build_bootimg: OP13_HMBIRD=0 but $p is present" >&2; exit 1; }
	done
	if grep -qx 'oplus_bsp_sched_ext\.ko' "$T/rd/lib/modules/k618_batch.load" "$T/rd/lib/modules/modules.load" 2>/dev/null; then
		echo "build_bootimg: OP13_HMBIRD=0 but oplus_bsp_sched_ext.ko is in load lists" >&2
		exit 1
	fi
	for symbol in scx_bpf_dispatch scx_bpf_consume; do
		if awk -v s="$symbol" '$3 == s { found = 1 } END { exit !found }' "$O/System.map"; then
			echo "build_bootimg: OP13_HMBIRD=0 but $O/System.map still contains HMBird alias $symbol" >&2
			exit 1
		fi
	done
	for marker in "SELinux: k618 applied HMBird II compatibility rules" "oplus_hmbird_proc"; do
		if grep -aFq "$marker" "$O/arch/arm64/boot/Image"; then
			echo "build_bootimg: OP13_HMBIRD=0 but kernel Image still contains HMBird marker: $marker" >&2
			exit 1
		fi
	done
fi

# 校验 HybridSwap 的 memcg v2 cgroup 符号。
if [ "$OP13_MEMCOMP" != 1 ] && [ -f "$K/oplus_bsp_hybridswap_zram.ko" ]; then
	hs_undef=$(llvm-nm -u "$K/oplus_bsp_hybridswap_zram.ko" | awk '{print $NF}')
	echo "$hs_undef" | grep -qx 'cgroup_add_dfl_cftypes' \
		|| { echo "build_bootimg: oplus_bsp_hybridswap_zram.ko lacks cgroup_add_dfl_cftypes" >&2; exit 1; }
	if echo "$hs_undef" | grep -qx 'cgroup_add_legacy_cftypes'; then
		echo "build_bootimg: oplus_bsp_hybridswap_zram.ko still imports cgroup_add_legacy_cftypes" >&2
		exit 1
	fi
fi

for src in "${BUILD_ID_SRCS[@]}"; do
	mod=$(basename "$src")
	id=$(build_id "$src")
	[ -n "$id" ] && [ "$id" = "$(build_id "$T/rd/lib/modules/$mod")" ] \
		|| { echo "build_bootimg: $mod missing or mismatched in boot-full" >&2; exit 1; }
	printf '%s\t%s\n' "$id" "$(realpath --relative-to="$ROOT" "$src")"
done > "$B/full/module-build-ids.tsv"

# 确保所有带分离 .BTF 的模块同时包含 .BTF.base，以支持重链接后的干净重定位。
if grep -q '^CONFIG_DEBUG_INFO_BTF_MODULES=y' "$O/.config"; then
	python3 -I - "$T/rd/lib/modules" <<'PY'
import os, struct, sys

def has_sections(path):
    data = open(path, "rb").read()
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
    names = set()
    for i in range(e_shnum):
        sh_name = struct.unpack_from("<I", data, e_shoff + i * e_shentsize)[0]
        end = data.index(b"\0", shstr_off + sh_name)
        names.add(data[shstr_off + sh_name:end])
    return b".BTF" in names, b".BTF.base" in names

missing = []
btf_cnt = 0
for f in sorted(os.listdir(sys.argv[1])):
    if not f.endswith(".ko"):
        continue
    has_btf, has_base = has_sections(os.path.join(sys.argv[1], f))
    if has_btf:
        btf_cnt += 1
        if not has_base:
            missing.append(f)
if missing:
    sys.exit(f"build_bootimg: {len(missing)} modules have .BTF without .BTF.base: {', '.join(missing[:10])}")
print(f"build_bootimg: BTF.base check passed ({btf_cnt} modules)")
PY
fi

# 将 zstd 压缩的 initramfs 模块层打包进 Image，并生成 96 MB AVB 签名的 boot-full.img。
(cd "$T/rd" && find lib k618_umh | sort | cpio -o -H newc -R 0:0 --quiet) > "$B/initramfs-full.cpio"
echo "build_bootimg: layer $(du -h "$B/initramfs-full.cpio" | cut -f1) uncompressed"
cp "$O/Module.symvers" "$B/Module.symvers.before"

BOOT_PART=$((96 * 1024 * 1024))
GKI_CMDLINE=$(sed -n 's/^CONFIG_CMDLINE="\(.*\)"$/\1/p' "$O/.config")
GKI_CMDLINE=${GKI_CMDLINE%" $CMDLINE"}
[[ "$GKI_CMDLINE" == *kvm-arm.mode=protected*bootconfig* ]] \
	|| { echo "build_bootimg: gki_defconfig's command line is gone: $GKI_CMDLINE"; exit 1; }

"$C/scripts/config" --file "$O/.config" --set-str INITRAMFS_SOURCE "$B/initramfs-full.cpio" \
	-d INITRAMFS_FORCE -e RD_ZSTD -e INITRAMFS_COMPRESSION_ZSTD \
	--set-str CMDLINE "$GKI_CMDLINE $CMDLINE"
"${KMAKE[@]}" olddefconfig > /dev/null
grep -qxF "CONFIG_CMDLINE=\"$GKI_CMDLINE $CMDLINE\"" "$O/.config" \
	|| { echo "build_bootimg: the command line did not go into the kernel"; exit 1; }
"${KMAKE[@]}" "${AFDO[@]}" -j"$J" Image > "$B/relink.log" 2>&1 || { tail -30 "$B/relink.log"; exit 1; }
cmp -s <(awk -F'\t' '$3 == "vmlinux"' "$B/Module.symvers.before" | sort) <(sort "$O/vmlinux.symvers") \
	|| { echo "build_bootimg: the relinked kernel's exports differ from the modules' build"; exit 1; }
# 打包层 KMI 校验（OP13_STRICT_GKI=1）：在最终 Image 重链接并生成最新 vmlinux.symvers 之后，
# 校验最终 vmlinux.symvers + 实际入包 .ko 导出的 __crc_* 符号对照 Google 官方 abi.stg，
# 确保最终 boot-full.img 本身完整提供全部 10,113 项 KMI 符号（0 缺失、0 不一致、0 冲突）。
if [ "$OP13_STRICT_GKI" = 1 ]; then
	python3 -I "$ROOT/tools/check_gki_abi.py" --check-stg --strict \
		--vmlinux-symvers "$O/vmlinux.symvers" --modules-dir "$T/rd/lib/modules"
fi
python3 "$ROOT/src/mkbootimg/mkbootimg.py" --header_version 4 --kernel "$O/arch/arm64/boot/Image" \
	--cmdline "$CMDLINE" -o "$B/boot-full.img"
grep -q '^CONFIG_INITRAMFS_COMPRESSION_ZSTD=y' "$O/.config" \
	|| { echo "build_bootimg: the layer is not zstd-compressed"; exit 1; }
size=$(stat -c %s "$B/boot-full.img")
echo "build_bootimg: boot-full.img $size bytes (boot partition $BOOT_PART)"
[ "$size" -le "$BOOT_PART" ] || { echo "build_bootimg: boot-full.img is larger than the 96 MB boot partition"; exit 1; }

# 使用固定版本的 AOSP avbtool 1.3.0 与测试密钥添加匹配原厂属性的 AVB hash footer。
AVB_REV=761178607206f4cb2af79ed9eec52d8cbd814adb
AVB=$B/avb
mkdir -p "$AVB"
avb_get() {
	[ "$(sha256sum "$3" 2>/dev/null | cut -d' ' -f1)" = "$2" ] && return
	curl -fsSL --retry 5 "https://android.googlesource.com/platform/external/avb/+/$AVB_REV/$1?format=TEXT" \
		| base64 -d > "$3.tmp"
	[ "$(sha256sum "$3.tmp" | cut -d' ' -f1)" = "$2" ] || { echo "build_bootimg: $1: not the pinned file"; exit 1; }
	mv -f "$3.tmp" "$3"
}
avb_get avbtool.py e5a664a38db623da00f080219bc0ee60a640a9dc4a872803616fae4938ac749b "$AVB/avbtool.py"
avb_get test/data/testkey_rsa4096.pem 6a224754880a57ab9cbd308267cd157d94cf05a1c8cb851aec4090e045d24121 "$AVB/testkey_rsa4096.pem"
avb_prop() { sed -n "s/^$1=//p" "$ST/avb-boot.txt"; }
AVB_OSV=$(avb_prop os_version); AVB_SPL=$(avb_prop security_patch); AVB_FP=$(avb_prop fingerprint)
[[ "$AVB_OSV" =~ ^[0-9]+(\.[0-9]+){0,2}$ && "$AVB_SPL" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ && "$AVB_FP" =~ ^[^[:space:]]+/[^[:space:]]+:[^[:space:]]+$ ]] \
	|| { echo "build_bootimg: device/op13/stock/avb-boot.txt: os_version '$AVB_OSV', security_patch '$AVB_SPL', fingerprint '$AVB_FP'"; exit 1; }

python3 -I "$AVB/avbtool.py" add_hash_footer --image "$B/boot-full.img" --partition_size "$BOOT_PART" \
	--partition_name boot --algorithm SHA256_RSA4096 --key "$AVB/testkey_rsa4096.pem" \
	--prop "com.android.build.boot.os_version:$AVB_OSV" \
	--prop "com.android.build.boot.fingerprint:$AVB_FP" \
	--prop "com.android.build.boot.security_patch:$AVB_SPL"
python3 -I "$AVB/avbtool.py" info_image --image "$B/boot-full.img" > "$B/boot-full.img.avb.txt"
grep -q "Image size: *$BOOT_PART bytes" "$B/boot-full.img.avb.txt" && grep -q "Partition Name: *boot" "$B/boot-full.img.avb.txt" \
	&& grep -qF "com.android.build.boot.os_version -> '$AVB_OSV'" "$B/boot-full.img.avb.txt" \
	&& grep -qF "com.android.build.boot.fingerprint -> '$AVB_FP'" "$B/boot-full.img.avb.txt" \
	&& grep -qF "com.android.build.boot.security_patch -> '$AVB_SPL'" "$B/boot-full.img.avb.txt" \
	&& [ "$(stat -c %s "$B/boot-full.img")" = "$BOOT_PART" ] || { echo "build_bootimg: boot-full.img: no AVB footer"; cat "$B/boot-full.img.avb.txt"; exit 1; }
echo "build_bootimg: boot-full.img: AVB footer (boot, os_version $AVB_OSV, security_patch $AVB_SPL)"

cp "$O/vmlinux.unstripped" "$B/full/vmlinux"
cp "$O/.config" "$B/full/kernel.config"
cp "$O/kernel/config_data.gz" "$B/full/config.gz"
cp "$B/relink.log" "$B/full/relink.log"
cp "$B/crc.txt" "$B/full/crc.txt"
build_id "$B/full/vmlinux" > "$B/full/build-id.txt"
test -s "$B/full/build-id.txt"
(
	cd "$B"
	sha256sum boot-full.img full/vmlinux full/kernel.config full/config.gz full/build-id.txt \
		full/module-build-ids.tsv Module.symvers.before full/crc.txt > full/SHA256SUMS
)

# 恢复不含 initramfs 层的 .config，确保后续树外模块构建面对干净的 GKI 配置。
"$C/scripts/config" --file "$O/.config" --set-str INITRAMFS_SOURCE "" --set-str CMDLINE "$GKI_CMDLINE"
"${KMAKE[@]}" olddefconfig > /dev/null
echo "build_bootimg: $REL, $(ls "$T"/rd/lib/modules/*.ko | wc -l) modules in the layer"
ls -la "$B/boot-full.img" | awk '{print "build_bootimg: boot-full.img", $5, "bytes"}'
sha256sum "$B/boot-full.img" | cut -c1-16
