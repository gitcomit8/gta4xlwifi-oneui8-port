#!/usr/bin/env bash
set -euo pipefail
W="/home/amb/s6lite-oneui-port/UN1CA/out/m1/work"
OV="/home/amb/s6lite-oneui-port/baseline_overlay"

# Remove donor files that were deleted in the working baseline
rm -rf "$W/system/system/priv-app/KnoxGuard" \
	"$W/system/system/framework/services.jar.prof" \
	"$W/system/system/framework/oat" \
	"$W/system/system/framework/services.odex" \
	"$W/system/system/framework/services.vdex" \
	"$W/vendor/etc/SoundBoosterParam.txt"
rm -f "$W/system/system/system_ext/apex"/com.android.vndk.v31.apex

# Copy all tracked baseline overlay files into work/
cp -a "$OV"/. "$W"/
echo "Applied baseline_overlay -> $W"
