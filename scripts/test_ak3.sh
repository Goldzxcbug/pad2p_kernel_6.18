#!/bin/bash
# test_ak3.sh <AnyKernel3 zip> <boot image> [boot image...]: flash the zip onto a fake boot partition
# holding each image, with the zip's own update steps (its anykernel.sh, ak3-core.sh and arm64
# magiskboot; on an x86 host through qemu-user's binfmt), then check the partition: the zip's kernel in
# it, the header otherwise the image's own, and its AVB footer's properties (the security patch level
# the keystore sees) unchanged.
#
# Without an image it makes a stock-like one: a header-v4 boot with only a kernel (as GKI's) and an AVB
# footer with a ROM's boot properties, signed with AOSP's test key. avbtool and the key are the pinned
# ones (scripts/build_bootimg.sh). What differs from a phone: the partition is a file (ak3-core's block
# detection takes a path; its "dd if=/dev/zero" fill is bounded to the partition's size), getprop answers
# as the phone in Android (slot _a, SM8750), and the shell is the host's bash.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
ZIP=$(realpath "${1:?usage: test_ak3.sh <zip> [boot image...]}"); shift
PART=$((96 * 1024 * 1024))
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
AVB_REV=761178607206f4cb2af79ed9eec52d8cbd814adb
get() {	# get <path in platform/external/avb> <sha256> <out>
	local c=$ROOT/out/boot/avb/$(basename "$1")
	if [ "$(sha256sum "$c" 2>/dev/null | cut -d' ' -f1)" = "$2" ]; then cp "$c" "$3"; return; fi
	curl -fsSL --retry 5 "https://android.googlesource.com/platform/external/avb/+/$AVB_REV/$1?format=TEXT" | base64 -d > "$3"
	[ "$(sha256sum "$3" | cut -d' ' -f1)" = "$2" ] || { echo "test_ak3: $1: not the pinned file"; exit 1; }
}
get avbtool.py e5a664a38db623da00f080219bc0ee60a640a9dc4a872803616fae4938ac749b "$T/avbtool.py"
get test/data/testkey_rsa4096.pem 6a224754880a57ab9cbd308267cd157d94cf05a1c8cb851aec4090e045d24121 "$T/key.pem"
avb() { python3 "$T/avbtool.py" "$@"; }
props() { avb info_image --image "$1" | grep -E '^ *Prop: '; }

imgs=("$@")
if [ ${#imgs[@]} = 0 ]; then
	# a stock-like boot: a raw "6.6" kernel only, header v4, the footer a ROM's boot carries
	{ printf 'Linux version 6.6.118-android15-8-stocklike (test_ak3)\n'; head -c 30000000 /dev/urandom; } > "$T/k66"
	python3 "$ROOT/src/mkbootimg/mkbootimg.py" --header_version 4 --kernel "$T/k66" -o "$T/stocklike.img"
	avb add_hash_footer --image "$T/stocklike.img" --partition_name boot --partition_size "$PART" \
		--algorithm SHA256_RSA4096 --key "$T/key.pem" \
		--prop com.android.build.boot.os_version:15 \
		--prop com.android.build.boot.fingerprint:qti/sun/sun:15/AP3A.240617.008/1700000000000:user/release-keys \
		--prop com.android.build.boot.security_patch:2025-01-01
	imgs=("$T/stocklike.img")
fi

mkdir -p "$T/zipx" && (cd "$T/zipx" && unzip -q "$ZIP")
ZK=$T/zipx/Image
[ -f "$ZK" ] || { echo "test_ak3: no Image in the zip"; exit 1; }
fail=
for img in "${imgs[@]}"; do
	name=$(basename "$img")
	[ "$(stat -c %s "$img")" = "$PART" ] || { echo "test_ak3: $name: not a whole 96 MB boot partition"; fail=1; continue; }
	A=$T/ak && rm -rf "$A" && mkdir -p "$A/bin" "$T/dev" && (cd "$A" && unzip -q "$ZIP")
	# On hosts without binfmt, run the zip's own magiskboot via qemu-user.
	if [ -n "${QEMU_AARCH64:-}" ]; then
		mv "$A/tools/magiskboot" "$A/tools/magiskboot.arm64"
		printf '%s\n' '#!/bin/sh' 'exec "$QEMU_AARCH64" "$0.arm64" "$@"' > "$A/tools/magiskboot"
		chmod +x "$A/tools/magiskboot"
	fi
	cp "$img" "$T/dev/boot_a"
	# the zip's anykernel.sh with the partition as a path, and ak3-core.sh taking any absolute path
	sed -i "s|^BLOCK=boot;|BLOCK=$T/dev/boot;|" "$A/anykernel.sh"
	sed -i 's|^    /dev/\*)$|    /*)|' "$A/tools/ak3-core.sh"
	grep -q "^BLOCK=$T/dev/boot;" "$A/anykernel.sh" && grep -q '^    /\*)$' "$A/tools/ak3-core.sh" \
		|| { echo "test_ak3: the zip's scripts changed shape (BLOCK=boot, ak3-core's /dev/* case)"; exit 1; }
	cat > "$T/run.sh" <<'EOF'
set +e
getprop() { case $1 in ro.boot.slot_suffix) echo _a;; ro.soc.model) echo SM8750;; ro.product.model) echo "${TEST_MODEL:-OPD2413}";; sys.boot_completed) echo 1;; esac; }
dd() {	# the partition is a file: the zero fill stops at its size
	local a ifz= of=
	for a; do case $a in if=/dev/zero) ifz=1;; of=*) of=${a#of=};; esac; done
	if [ "$ifz" ] && [ -f "$of" ]; then head -c "$(stat -c %s "$of")" /dev/zero > "$of.z" && mv -f "$of.z" "$of"; return; fi
	command dd "$@" 2>/dev/null
}
blockdev() { :; }
export -f getprop dd blockdev
cd "$AKHOME"
. ./anykernel.sh
EOF
	run_zip() (
		export AKHOME=$A OUTFD=1 PATH="$A/tools:$PATH" BOOTMODE=true TEST_MODEL=$1
		bash "$T/run.sh" 1
	)
	# Another SM8750 device must be rejected before it can touch boot.
	if run_zip PJZ110 > "$T/reject" 2>&1 || ! grep -qF 'OPD2413) required' "$T/reject" || ! cmp -s "$img" "$T/dev/boot_a"; then
		echo "test_ak3: wrong-device guard failed"; exit 1
	fi
	run_zip OPD2413 > "$T/log" 2>&1 || { tail -40 "$T/log"; exit 1; }
	out=$T/dev/boot_a
	# the result: same size, the zip's kernel, the image's own footer properties and header otherwise
	bad=
	[ "$(stat -c %s "$out")" = "$PART" ] || bad="the partition is $(stat -c %s "$out") bytes"
	rm -rf "$T/u0" "$T/u1"
	python3 "$ROOT/src/mkbootimg/unpack_bootimg.py" --boot_img "$img" --out "$T/u0" --format mkbootimg > "$T/h0" 2>/dev/null || true
	python3 "$ROOT/src/mkbootimg/unpack_bootimg.py" --boot_img "$out" --out "$T/u1" --format mkbootimg > "$T/h1" 2>/dev/null \
		|| bad="${bad:+$bad; }the result does not unpack"
	[ -z "$bad" ] && { cmp -s "$T/u1/kernel" "$ZK" || bad="the kernel is not the zip's"; }
	[ -z "$bad" ] && { diff <(sed 's|[^ ]*/u0/|X/|g' "$T/h0") <(sed 's|[^ ]*/u1/|X/|g' "$T/h1") > /dev/null || bad="the header changed: $(diff <(sed 's|[^ ]*/u0/|X/|g' "$T/h0") <(sed 's|[^ ]*/u1/|X/|g' "$T/h1") | tr '\n' ' ')"; }
	[ -z "$bad" ] && { diff <(props "$img") <(props "$out") > /dev/null 2>&1 || bad="the AVB footer's properties changed: $(props "$out" 2>&1 | tr '\n' ' ')"; }
	[ -n "${TEST_AK3_VERBOSE:-}" ] && grep -v '^ *ui_print *$' "$T/log" | sed 's/^/  | /'
	if [ -n "$bad" ]; then
		echo "test_ak3: $name: FAIL: $bad"; sed 's/^/  | /' "$T/log" | grep -v '^  | *ui_print *$' | tail -40; fail=1
	else
		echo "test_ak3: $name: ok (kernel replaced; header and footer kept: $(props "$out" | sed -n "s/.*security_patch -> '\(.*\)'/patch level \1/p"))"
	fi
done
[ -z "$fail" ]
