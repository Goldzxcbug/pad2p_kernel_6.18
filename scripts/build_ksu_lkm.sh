#!/bin/bash
# build_ksu_lkm.sh: 按当前精确的 6.18 GKI 配置树外构建 KernelSU LKM
# （严格匹配结构体布局、kCFI 与 vermagic）。
# 内核 Image 本身保持纯净（不内置 KSU），按需使用生成的 .ko 修补 init_boot.img 即可。
#
# 用法：bash scripts/build_ksu_lkm.sh [all | kowsu | kernelsu | bakasu]...
#   默认（无参数）：all（依次构建 KowSU、官方 KernelSU 与 BakaSU LKM）。
set -e
. "$(dirname "$0")/env.sh"

OUT=$ROOT/out/ksu-lkm
[ -f "$O/.config" ] || { echo "build_ksu_lkm: configure the kernel first (tools/config_gki.sh)"; exit 1; }

# 解析需要构建的变体（优先级：命令行参数 > KSU_VARIANTS 环境变量 > all）
REQUESTED=("$@")
if [ "${#REQUESTED[@]}" -eq 0 ]; then
	if [ -n "${KSU_VARIANTS:-}" ]; then
		read -r -a REQUESTED <<< "$KSU_VARIANTS"
	else
		REQUESTED=(all)
	fi
fi

VARIANTS=()
add_variant() {
	local v=$1 existing
	for existing in "${VARIANTS[@]}"; do
		[ "$existing" = "$v" ] && return
	done
	VARIANTS+=("$v")
}
for arg in "${REQUESTED[@]}"; do
	case "$arg" in
		all)
			add_variant kowsu
			add_variant kernelsu
			add_variant bakasu
			;;
		kowsu)
			add_variant kowsu
			;;
		kernelsu|official)
			add_variant kernelsu
			;;
		bakasu)
			add_variant bakasu
			;;
		*)
			echo "build_ksu_lkm: unknown variant '$arg' (expected: all, kowsu, kernelsu, bakasu)"
			exit 1
			;;
	esac
done

variant_src() {
	case "$1" in
		kowsu)    echo "$ROOT/src/KernelSU/kernel" ;;
		kernelsu) echo "$ROOT/src/KernelSU-Official/kernel" ;;
		bakasu)   echo "$ROOT/src/BakaSU/kernel" ;;
	esac
}

variant_out() {
	case "$1" in
		kowsu)    echo "$OUT/android17-6.18_kernelsu-kowsu.ko" ;;
		kernelsu) echo "$OUT/android17-6.18_kernelsu-official.ko" ;;
		bakasu)   echo "$OUT/android17-6.18_kernelsu-bakasu.ko" ;;
	esac
}

for v in "${VARIANTS[@]}"; do
	src_dir=$(variant_src "$v")
	[ -f "$src_dir/Kbuild" ] || { echo "build_ksu_lkm: $src_dir missing for variant '$v' (scripts/fetch.sh)"; exit 1; }
done

# KernelSU LKM 会刻意引用未导出的内核符号（加载时由 ksuinit 通过 kallsyms 动态解析）。
# 此处临时修补 modpost.c 以跳过导出检查并生成空的 __versions 段（在 6.18 上同时生成合法的
# 空 __version_ext_names），脚本退出时自动恢复 modpost.c。完整 build_gki.sh 之后与独立
# LKM 构建模式均适用。
MODPOST=$C/scripts/mod/modpost.c
MODPOST_BAK=$OUT/modpost.c.bak
mkdir -p "$OUT"
cp "$MODPOST" "$MODPOST_BAK"
restore_modpost() {
	if [ -f "$MODPOST_BAK" ]; then
		cp "$MODPOST_BAK" "$MODPOST"
		rm -f "$MODPOST_BAK"
		"${KMAKE[@]}" -j"$J" scripts/mod/modpost > /dev/null 2>&1 || true
	fi
}
trap restore_modpost EXIT

sed -i -E 's/^([[:space:]]*)check_exports\(mod\);/\1\/\/ check_exports(mod);/' "$MODPOST"
sed -i -E 's/^([[:space:]]*)s->module = exp->module;/\1\/\/ s->module = exp->module;/' "$MODPOST"
sed -i 's/^static void check_exports(/static void __attribute__((unused)) check_exports(/' "$MODPOST"
sed -i 's/__version_ext_names\\") =\\n/__version_ext_names\\") = \\"\\"\\n/' "$MODPOST"
grep -q '// check_exports(mod);' "$MODPOST" || { echo "build_ksu_lkm: modpost patch failed"; exit 1; }

# 所有待构建变体共用的一次性内核准备工作
PREP_LOG=$ROOT/out/ksu-lkm-prep.log
{
	"${KMAKE[@]}" -j"$J" modules_prepare
	[ -f "$O/security/selinux/flask.h" ] || "${KMAKE[@]}" -j"$J" security/selinux/built-in.a
	[ -f "$O/usr/include/linux/unistd.h" ] || "${KMAKE[@]}" -j"$J" headers_install INSTALL_HDR_PATH="$O/usr"
} > "$PREP_LOG" 2>&1 || {
	grep -E ': (fatal )?error: |\*\*\* |ERROR:' "$PREP_LOG" | head -30 || tail -30 "$PREP_LOG"
	echo "build_ksu_lkm: kernel prep FAILED"
	exit 1
}

REL=$(cat "$O/include/config/kernel.release")

verify_empty_versions() {
	python3 - "$1" <<'PY'
import struct, sys
data = open(sys.argv[1], "rb").read()
assert data[:4] == b"\x7fELF" and data[4] == 2, "not ELF64"
e_shoff = struct.unpack_from("<Q", data, 40)[0]
e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
for i in range(e_shnum):
    off = e_shoff + i * e_shentsize
    sh_name = struct.unpack_from("<I", data, off)[0]
    sh_size = struct.unpack_from("<Q", data, off + 32)[0]
    end = data.index(b"\0", shstr_off + sh_name)
    if data[shstr_off + sh_name:end] == b"__versions":
        if sh_size != 0:
            sys.exit(f"__versions size must be 0, got {sh_size}")
        sys.exit(0)
sys.exit("missing __versions section")
PY
}

build_variant() {
	local variant=$1
	local ksu_src out_ko build_dir log start ko vm rev extra_args=()

	ksu_src=$(variant_src "$variant")
	out_ko=$(variant_out "$variant")
	build_dir=$OUT/build-$variant
	log=$ROOT/out/ksu-lkm-$variant.log

	case "$variant" in
		kowsu)
			# 默认匹配 KowSU 管理器包名（com.kowx712.supermanager）
			extra_args=(CONFIG_KSU=m KSU_PACKAGE_NAME="${KSU_PACKAGE_NAME:-com.kowx712.supermanager}")
			;;
		kernelsu)
			# 官方 tiann/KernelSU（使用 me.weishu.kernelsu 与官方签名默认值）
			extra_args=(CONFIG_KSU=m)
			;;
		bakasu)
			# BakaSU LKM（ddk_compatible.mk）：启用 tracepoint hook 与多管理器支持（BakaSU/KernelSU/KowSU）
			extra_args=(CONFIG_KSU=m CONFIG_KSU_TRACEPOINT_HOOK=y CONFIG_KSU_MULTI_MANAGER_SUPPORT=y)
			;;
	esac

	rm -rf "$build_dir"
	mkdir -p "$build_dir/preinit" "$build_dir/compat" "$build_dir/tools/code_generation/syscall_no"

	start=$(date +%s)
	"${KMAKE[@]}" M="$ksu_src" MO="$build_dir" "${extra_args[@]}" -j"$J" modules > "$log" 2>&1 || {
		grep -E ': (fatal )?error: |\*\*\* |ERROR:' "$log" | head -30 || tail -30 "$log"
		echo "build_ksu_lkm ($variant): FAILED after $(( $(date +%s) - start )) s"
		exit 1
	}

	ko=$build_dir/kernelsu.ko
	[ -f "$ko" ] || { echo "build_ksu_lkm ($variant): kernelsu.ko missing after build"; exit 1; }

	# 若 vmlinux 存在（完整构建），运行 KernelSU 自带的 check_symbol 进行符号校验；
	# 否则至少校验 __versions 段存在且为空。
	if [ -f "$O/vmlinux" ] && [ -f "$ksu_src/tools/check_symbol.c" ]; then
		clang "$ksu_src/tools/check_symbol.c" -o "$build_dir/check_symbol"
		"$build_dir/check_symbol" "$ko" "$O/vmlinux"
	else
		verify_empty_versions "$ko"
	fi

	# 仅裁剪调试信息；保持未签名状态以便 ksuinit 在内存中重定位 ELF
	llvm-strip --strip-debug -o "$out_ko" "$ko"
	vm=$(modinfo -F vermagic "$out_ko" 2>/dev/null || true)
	rev=$(git -C "$ksu_src/.." rev-parse HEAD)
	echo "build_ksu_lkm ($variant $rev): built in $(( $(date +%s) - start )) s -> $out_ko ($(du -h "$out_ko" | cut -f1), vermagic: $vm)"
	echo "$vm" | grep -qF "$REL" || { echo "build_ksu_lkm ($variant): vermagic mismatch (expected $REL)"; exit 1; }
	printf '%s %s %s\n' "${out_ko##*/}" "$rev" "$REL" >> "$OUT/ksu-revisions.txt"
}

: > "$OUT/ksu-revisions.txt"
for v in "${VARIANTS[@]}"; do
	build_variant "$v"
done
