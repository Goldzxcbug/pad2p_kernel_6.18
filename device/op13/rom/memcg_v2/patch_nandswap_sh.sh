#!/system/bin/sh
# Safe helper to adapt ColorOS 16 /product/bin/init.oplus.nandswap.sh for
# cgroup v2 memcg (e.g. inside a KernelSU module overlay at
# /data/adb/modules/<mod>/system/product/bin/init.oplus.nandswap.sh).
#
# Usage:
#   sh patch_nandswap_sh.sh [INPUT_SCRIPT] [OUTPUT_SCRIPT]
# Defaults:
#   INPUT_SCRIPT=/product/bin/init.oplus.nandswap.sh
#   OUTPUT_SCRIPT=./init.oplus.nandswap.sh
#
# What it fixes:
# 1. Removes the OnePlus 16 empty-directory trap:
#      if [ -e "/dev/memcg/memory.stat" ] || [ -d "/dev/memcg" ]; then
#    so an unmounted /dev/memcg directory never diverts nandswap away from
#    /sys/fs/cgroup/.
# 2. Converts legacy ColorOS 16 scripts with hardcoded /dev/memcg/ paths to use
#    mountpoint-aware ${memcg_root_path} detection:
#      [ -e /dev/memcg/memory.stat ] && memcg_root_path="/dev/memcg/" || memcg_root_path="/sys/fs/cgroup/"

set -eu

SRC="${1:-/product/bin/init.oplus.nandswap.sh}"
DST="${2:-./init.oplus.nandswap.sh}"

if [ ! -r "$SRC" ]; then
	echo "patch_nandswap_sh: cannot read source script: $SRC" >&2
	exit 1
fi

TMP="${DST}.tmp.$$"
trap 'rm -f "$TMP"' EXIT

if grep -q 'memcg_root_path' "$SRC"; then
	# Newer ColorOS/OP16-style script that already uses $memcg_root_path:
	# strip the `-d "/dev/memcg"` empty-dir fallback trap.
	sed -E \
		-e 's|\[ -e "/dev/memcg/memory\.stat" \] \|\| \[ -d "/dev/memcg" \]|[ -e "/dev/memcg/memory.stat" ]|g' \
		-e 's|\[ -d "/dev/memcg" \] \|\| \[ -e "/dev/memcg/memory\.stat" \]|[ -e "/dev/memcg/memory.stat" ]|g' \
		"$SRC" > "$TMP"
else
	# Legacy ColorOS 16 (OPD2413) script with hardcoded /dev/memcg/ paths:
	# inject mountpoint-aware memcg_root_path right after the shebang and
	# rewrite /dev/memcg/ references to ${memcg_root_path}.
	awk '
	NR == 1 {
		print $0
		print ""
		print "# op13_memcg_v2: mountpoint-aware memcg root detection"
		print "if [ -e /dev/memcg/memory.stat ]; then"
		print "\tmemcg_root_path=\"/dev/memcg/\""
		print "else"
		print "\tmemcg_root_path=\"/sys/fs/cgroup/\""
		print "fi"
		next
	}
	{
		gsub("/dev/memcg/", "${memcg_root_path}")
		print
	}
	' "$SRC" > "$TMP"
fi

if command -v sh >/dev/null 2>&1; then
	sh -n "$TMP"
fi

mv "$TMP" "$DST"
chmod 0755 "$DST"
trap - EXIT
echo "patch_nandswap_sh: wrote v2-compatible script to $DST"
