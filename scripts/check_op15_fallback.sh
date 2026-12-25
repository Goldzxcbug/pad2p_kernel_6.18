#!/bin/bash
# check_op15_fallback.sh [summary.txt]: 检查在 build_vendor.sh 第一轮（OnePlus 13 树）中失败
# 并回退到 OnePlus 15 的 6.12 代码树构建的 OnePlus 驱动。此类回退本身不会导致构建失败，
# 但 OnePlus 15 驱动可能与 OnePlus 13 用户态（如 rmnet_shs 的 /proc/shs，见 test-78）或其他
# OnePlus 13 驱动存在不兼容，且 MODVERSIONS 只能校验导出符号类型，无法捕获双方共享的其他结构体差异。
# 下方白名单均已逐一比对确认可接受；出现任何未审查的回退即报错。源自 walunt236/op13_kernel_6.18 (ccc2731)。
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SUMMARY=${1:-$ROOT/out/vendor-log/summary.txt}
# OnePlus 15 版本即 OnePlus 13 驱动的 6.12 移植版：kmsg_wb、last_boot_reason、kswapd_opt、
# proactive_compact。memleak_detect 虽会构建，但不会打包进镜像（见 build_bootimg.sh）。
# Wi-Fi 驱动（qca_cld3_*）不再允许回退：OnePlus 13 版本已可正常构建（scripts/vendor_fix618.py），
# 而 OnePlus 15 的 qcacld 版本过新，与 OnePlus 13 固件及 Wi-Fi 配置不匹配（疑似导致 #5 中的休眠失败）。
ACCEPTED="oplus_bsp_dfr_kmsg_wb oplus_bsp_dfr_last_boot_reason oplus_bsp_kswapd_opt oplus_bsp_proactive_compact
	oplus_bsp_memleak_detect"

[ -f "$SUMMARY" ] || { echo "check_op15_fallback: no $SUMMARY (build_vendor.sh did not run)"; exit 1; }
split=$(grep -n '^build_vendor: pass 1 built' "$SUMMARY" | head -1 | cut -d: -f1 || true)
[ -n "$split" ] || { echo "check_op15_fallback: no end of pass 1 in $SUMMARY"; exit 1; }
# 第一轮失败的模块（Bazel 模块格式为 "FAILED (op13, ..."，Makefile 模块格式为 "FAILED (vendor/..."）
failed1=$(head -n "$split" "$SUMMARY" | sed -nE 's/^build_vendor: ([^ :]+): FAILED .*/\1/p' | sort -u)
# 第一轮之后由 OnePlus 15 代码树构建成功的模块
built15=$(tail -n +"$split" "$SUMMARY" | sed -nE 's/^build_vendor: ([^ :]+): built \(op15.*/\1/p' | sort -u)
# 随后重试时又由 OnePlus 13 代码树构建成功的模块：不算回退
built13=$(tail -n +"$split" "$SUMMARY" | grep -E '^build_vendor: [^ :]+: built \(' | grep -v ': built (op15' \
	| sed -nE 's/^build_vendor: ([^ :]+): built .*/\1/p' | sort -u)
fallback=$(comm -12 <(echo "$failed1") <(echo "$built15") | comm -23 - <(echo "$built13") || true)
bad=
for m in $fallback; do
	if [[ " $(echo $ACCEPTED) " == *" $m "* ]]; then
		echo "check_op15_fallback: $m: the OnePlus 15's (accepted)"
	else
		echo "::error::$m: the OnePlus 13's failed (out/vendor-log), the OnePlus 15's was built instead"
		bad="$bad $m"
	fi
done
[ -z "$bad" ] || exit 1
echo "check_op15_fallback: no unreviewed OnePlus 15 fallback"
