#!/bin/bash
# stock_boot.sh <stock boot.img> [security patch, YYYY-MM-DD]: the stock boot image with this port's patch
# level in its AVB footer, to go back to the stock kernel after a flashed test build.
#
# A flashed boot's security patch level (its AVB footer) is what the bootloader reports to the keystore
# (KeyMint), which upgrades itself to it. After a build whose level is newer than the ROM's
# (device/op13/stock/avb-boot.txt: OPD2413 build properties), the ROM's own stock boot
# is a downgrade: it boot-loops into recovery. This keeps the stock kernel, ramdisk and the footer's OS
# version and fingerprint, and gives the footer the newer level (the default: this port's), signed with
# AOSP's test key as the port's images are (an unlocked bootloader takes any key). /data is untouched.
#
# Needs python3, curl and openssl (Termux: pkg install python curl openssl-tool). Output: <image>-spl<level>.img
set -euo pipefail
IMG=${1:?usage: stock_boot.sh <stock boot.img> [security patch YYYY-MM-DD]}
HERE=$(cd "$(dirname "$0")" && pwd)
SPL=${2:-$(sed -n 's/^security_patch=//p' "$HERE/../device/op13/stock/avb-boot.txt" 2>/dev/null || true)}
[[ "$SPL" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "stock_boot: give the security patch level (YYYY-MM-DD)"; exit 1; }
# the boot partition's size, and avbtool and its test key as scripts/build_bootimg.sh pins them
PART=100663296
AVB_REV=761178607206f4cb2af79ed9eec52d8cbd814adb
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
get() {	# get <path in platform/external/avb> <sha256> <out>
	curl -fsSL --retry 5 "https://android.googlesource.com/platform/external/avb/+/$AVB_REV/$1?format=TEXT" | base64 -d > "$3"
	[ "$(sha256sum "$3" | cut -d' ' -f1)" = "$2" ] || { echo "stock_boot: $1: not the pinned file"; exit 1; }
}
get avbtool.py e5a664a38db623da00f080219bc0ee60a640a9dc4a872803616fae4938ac749b "$T/avbtool.py"
get test/data/testkey_rsa4096.pem 6a224754880a57ab9cbd308267cd157d94cf05a1c8cb851aec4090e045d24121 "$T/key.pem"
avb() { python3 "$T/avbtool.py" "$@"; }
info=$(avb info_image --image "$IMG") || { echo "stock_boot: $IMG has no AVB footer (not a boot partition image?)"; exit 1; }
prop() { sed -n "s/^ *Prop: com.android.build.boot.$1 -> '\(.*\)'$/\1/p" <<< "$info"; }
OSV=$(prop os_version); FP=$(prop fingerprint); OLD=$(prop security_patch)
[ -n "$OSV" ] && [ -n "$FP" ] || { echo "stock_boot: $IMG's footer has no boot properties"; exit 1; }
grep -q 'Linux version 6\.18\.' "$IMG" 2>/dev/null && { echo "stock_boot: $IMG is a 6.18 test build, not the stock boot"; exit 1; }
OUT=${IMG%.img}-spl$SPL.img
cp "$IMG" "$OUT"
avb erase_footer --image "$OUT"
avb add_hash_footer --image "$OUT" --partition_name boot --partition_size "$PART" \
	--algorithm SHA256_RSA4096 --key "$T/key.pem" \
	--prop "com.android.build.boot.os_version:$OSV" \
	--prop "com.android.build.boot.fingerprint:$FP" \
	--prop "com.android.build.boot.security_patch:$SPL"
avb info_image --image "$OUT" | grep -qF "com.android.build.boot.security_patch -> '$SPL'" || { echo "stock_boot: the footer did not take"; exit 1; }
echo "stock_boot: $OUT (stock kernel; security patch $OLD -> $SPL, os_version $OSV)"
echo "flash it: fastboot flash boot $OUT   (or in TWRP: Install -> Install Image -> boot)"
