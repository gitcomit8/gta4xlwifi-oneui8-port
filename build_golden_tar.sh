#!/usr/bin/env bash
set -euo pipefail

REPO="/home/amb/s6lite-oneui-port"
M1="$REPO/UN1CA/out/m1"
GB="$REPO/golden_boot"
OUT_DIR="$REPO/snapshots"
OUT_TAR="${1:-$OUT_DIR/m1_oneui8_golden.tar}"
SKIP_BUNDLE="${2:-}"

export PATH="$REPO/UN1CA/out/tools/bin:$REPO/UN1CA/prebuilts/bin:$PATH"

for f in boot.img recovery.img vbmeta.img vbmeta_samsung.img; do
	if [ ! -s "$GB/$f" ]; then
		echo "[ERROR] Missing or empty $GB/$f" >&2
		exit 1
	fi
done

if [ "$SKIP_BUNDLE" != "--skip-bundle" ]; then
	echo "[1/4] Staging system,vendor from baseline_overlay..."
	python3 "$REPO/tools/build_m1_bundle.py" --stage system,vendor
else
	echo "[1/4] Skipping bundle stage (--skip-bundle)..."
fi

echo "[2/4] Packing sparse super.img..."
cd "$M1"
sys=$(( ( $(stat -c%s system.img) + 4095) / 4096 * 4096 ))
ven=$(( ( $(stat -c%s vendor.img) + 4095) / 4096 * 4096 ))
prd=$(( ( $(stat -c%s product.img) + 4095) / 4096 * 4096 ))
odm=$(( ( $(stat -c%s odm.img) + 4095) / 4096 * 4096 ))
sum=$(( sys + ven + prd + odm ))

if [ "$sum" -gt 6580862976 ]; then
	echo "[ERROR] Partition sum ($sum) exceeds group_basic budget (6580862976)" >&2
	exit 1
fi

rm -f super.img
lpmake --metadata-size 65536 --metadata-slots 2 \
	--device super:6585057280 --group group_basic:6580862976 \
	--partition system:readonly:$sys:group_basic  --image system=system.img \
	--partition vendor:readonly:$ven:group_basic  --image vendor=vendor.img \
	--partition product:readonly:$prd:group_basic --image product=product.img \
	--partition odm:readonly:$odm:group_basic     --image odm=odm.img \
	--sparse --output "$M1/super.img"

file "$M1/super.img" | grep -q "Android sparse image, version: 1.0"

echo "[3/4] Assembling Odin ustar archive -> $OUT_TAR"
mkdir -p "$OUT_DIR" "$(dirname "$OUT_TAR")"
STAGE_TMP=$(mktemp -d /tmp/golden_tar.XXXXXX)
trap 'rm -rf "$STAGE_TMP"' EXIT

cp -f "$GB/boot.img" "$GB/recovery.img" "$GB/vbmeta.img" "$GB/vbmeta_samsung.img" "$STAGE_TMP/"
cp -f "$M1/super.img" "$STAGE_TMP/super.img"

rm -f "$OUT_TAR" "${OUT_TAR}.sha256"
tar -H ustar -C "$STAGE_TMP" -cf "$OUT_TAR" boot.img super.img vbmeta.img vbmeta_samsung.img recovery.img
sha256sum "$OUT_TAR" > "${OUT_TAR}.sha256"

echo "[4/4] Verifying tarball..."
tar -tvf "$OUT_TAR"
ls -lh "$OUT_TAR"
