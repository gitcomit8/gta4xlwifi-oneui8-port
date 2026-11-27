	#!/usr/bin/env bash
	set -euo pipefail

	if [ "$#" -lt 1 ] || [ -z "$1" ]; then
		echo "Usage: $0 <output_tar_name.tar> [--skip-bundle]" >&2
		exit 1
	fi

	RAW_NAME="$(basename "$1")"
	case "$RAW_NAME" in
		*.tar) TAR_NAME="$RAW_NAME" ;;
		*)     TAR_NAME="${RAW_NAME}.tar" ;;
	esac

	SKIP_BUNDLE="${2:-}"

	ROOT_DIR="/home/amb/s6lite-oneui-port"
	OUT_M1="$ROOT_DIR/UN1CA/out/m1"
	WORK_M1="$OUT_M1/work"

	DEVICE_SIZE=6585057280
	GROUP_SIZE=6580862976
	METADATA_SIZE=65536
	METADATA_SLOTS=2

	align4k() {
		local sz="$1"
		echo $(( (sz + 4095) / 4096 * 4096 ))
	}

	cd "$ROOT_DIR"

	if [ "$SKIP_BUNDLE" != "--skip-bundle" ]; then
		python3 "$ROOT_DIR/tools/build_m1_bundle.py" --stage system,vendor
	fi

	test -L "$WORK_M1/system/init" -o -f "$WORK_M1/system/init"
	test -x "$WORK_M1/system/system/bin/init"
	grep -E 'erofs' "$WORK_M1/vendor/etc/fstab.exynos9611"

	for img in "$OUT_M1/system.img" "$OUT_M1/vendor.img"; do
		test -f "$img"
		dump.erofs -s "$img" | grep -iE 'feature|incompat|compat'
	done

	cd "$OUT_M1"
	rm -f super.img super_*.raw super_sparse.img "$OUT_M1/$TAR_NAME"

	sys=$(align4k "$(stat -c%s system.img)")
	ven=$(align4k "$(stat -c%s vendor.img)")
	prd=$(align4k "$(stat -c%s product.img)")
	odm=$(align4k "$(stat -c%s odm.img)")
	sum=$((sys + ven + prd + odm))

	echo "Sizes (4K-aligned): system=$sys vendor=$ven product=$prd odm=$odm sum=$sum budget=$GROUP_SIZE"
	if [ "$sum" -gt "$GROUP_SIZE" ]; then
		echo "ERROR: Partition sum ($sum) exceeds group_basic budget ($GROUP_SIZE)" >&2
		exit 1
	fi

	lpmake \
		--metadata-size "$METADATA_SIZE" \
		--metadata-slots "$METADATA_SLOTS" \
		--device "super:$DEVICE_SIZE" \
		--group "group_basic:$GROUP_SIZE" \
		--partition "system:readonly:${sys}:group_basic" --image "system=$OUT_M1/system.img" \
		--partition "vendor:readonly:${ven}:group_basic" --image "vendor=$OUT_M1/vendor.img" \
		--partition "product:readonly:${prd}:group_basic" --image "product=$OUT_M1/product.img" \
		--partition "odm:readonly:${odm}:group_basic" --image "odm=$OUT_M1/odm.img" \
		--sparse \
		--output "$OUT_M1/super.img"

	if [ "${SKIP_VERIFY:-0}" != "1" ]; then
	TMP_RAW="/tmp/m1_verify_super_$$.raw"
	TMP_DIR="/tmp/m1_verify_unpack_$$"
	trap 'rm -rf "$TMP_RAW" "$TMP_DIR"' EXIT

	mkdir -p "$TMP_DIR"
	simg2img "$OUT_M1/super.img" "$TMP_RAW"
	for p in system vendor product odm; do
		lpunpack --partition="$p" "$TMP_RAW" "$TMP_DIR" >/dev/null 2>&1
		cmp -s "$TMP_DIR/$p.img" "$OUT_M1/$p.img"
		echo "Verified $p: MATCH ($(stat -c%s "$OUT_M1/$p.img") bytes)"
	done
	fi

	tar -H ustar -cf "$OUT_M1/$TAR_NAME" super.img
	tar -tvf "$OUT_M1/$TAR_NAME"
	file "$OUT_M1/super.img"

