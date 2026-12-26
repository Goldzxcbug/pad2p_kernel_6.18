#!/bin/bash
# Build stock SM8750 trace modules against the unmodified strict ACK core.
set -e
. "$(dirname "$0")/env.sh"
[ "$OP13_STRICT_GKI" = 1 ] || exit 0
D=$ROOT/out/coresight
P=$ROOT/scripts/coresight
A=$C/drivers/hwtracing/coresight
V=$S/drivers/hwtracing/coresight
grep -qx 'CONFIG_CORESIGHT=m' "$O/.config"
for provider in stm_core qcom_scmi_client; do
	[ -s "$S/$provider.ko" ] || { echo "CoreSight: missing SoC provider $provider.ko" >&2; exit 1; }
done
mkdir -p "$D"
W=$(mktemp -d "$D/build.XXXXXXXX")
trap 'rm -rf "$W"' EXIT
cp "$A"/*.h "$A"/coresight-{tmc-core,tmc-etf,tmc-etr,stm,cti-core,cti-platform,cti-sysfs,tpdm,tpda,tnoc,dummy}.c "$W/"
cp "$V"/coresight-{tgu,csr,remote-etm,tmc-sec,qmi,uetm}.c "$V"/coresight-{qmi,common}.h "$W/"
cp "$P/Kbuild" "$P/sun-helper.h" "$W/"
patch -s --batch --forward -F0 -d "$W" -p1 < "$P/sun.patch"
"${KMAKE[@]}" M="$W" SOC_INC="$S/include" KBUILD_EXTRA_SYMBOLS="$S/Module.symvers" -j"$J" modules
mkdir -p "$W/modules"
for m in "${SUN_TRACE_MODULES[@]}"; do
	test -s "$W/$m.ko"
	cp "$W/$m.ko" "$W/modules/"
done
cp "$W/Module.symvers" "$D/"
rm -rf "$D/modules"
mv "$W/modules" "$D/modules"
echo "CoreSight: built ${#SUN_TRACE_MODULES[@]} SM8750 modules against ACK"
