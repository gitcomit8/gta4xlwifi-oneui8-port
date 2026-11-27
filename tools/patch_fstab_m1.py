#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Apply the M1 fstab transform to ONE fstab.exynos9611 (vendor copy or the boot
# ramdisk copy). Both must be transformed, and this is the only place the rules
# live.
#
# Rules for M1:
#   - drop avb=vbmeta / avb_keys=... and the bare avb flag (verification off)
#   - every repacked partition is erofs: UN1CA builds all WORK_DIR partitions
#     with TARGET_OS_FILE_SYSTEM_TYPE (erofs), so system/product/vendor/odm
#     must all say erofs. prism/optics/metadata/cache/userdata are not
#     repacked and keep their stock types.
#   - every erofs line's mount options are forced to strictly "ro": erofs is
#     read-only, so ext4-only flags (barrier=1, errors=panic, discard, ...)
#     are invalid and fs_mgr refuses the mount.
#   - userdata loses fileencryption=ice (and metadata_encryption/keydirectory
#     if a variant ever carries them)
#   - userdata gains "formattable": a wiped/zeroed sda32 has no f2fs superblock,
#     so without it mount_all --late hard-fails instead of letting vold format
#     the partition. (STOCK_FS_TABLE_EDIT is what normally adds this flag.)
#   - keep logical, first_stage_mount, wait, check, quota
#
# Usage: python3 tools/patch_fstab_m1.py <fstab> [--check]

import re
import sys

EROFS_PARTITIONS = {"system", "product", "vendor", "odm"}
DROP_FLAGS = re.compile(r"^(avb(=.*)?|avb_keys=.*|fileencryption=.*|"
                        r"metadata_encryption=.*|keydirectory=.*)$")


def transform_fs_mgr_flags(flags):
    kept = [f for f in flags.split(",") if f and not DROP_FLAGS.match(f)]
    return ",".join(kept)


def main():
    path = sys.argv[1]
    check_only = "--check" in sys.argv
    out = []
    changes = []

    with open(path) as fh:
        for line in fh:
            stripped = line.rstrip("\n")
            if not stripped or stripped.lstrip().startswith("#"):
                out.append(stripped)
                continue
            cols = stripped.split()
            if len(cols) < 5:
                out.append(stripped)
                continue
            src, mnt, fstype, mnt_flags, fs_mgr = cols[0], cols[1], cols[2], cols[3], cols[4]
            new_type, new_flags = fstype, transform_fs_mgr_flags(fs_mgr)

            if mnt.lstrip("/") in EROFS_PARTITIONS and fstype == "ext4":
                new_type = "erofs"
            if mnt.lstrip("/") in EROFS_PARTITIONS and fstype not in ("ext4", "erofs"):
                raise SystemExit("%s: unexpected fstype %s" % (mnt, fstype))
            # erofs is read-only: any other mount option is invalid for fs_mgr
            if new_type == "erofs":
                mnt_flags = "ro"


            if mnt.lstrip("/") == "data" and "formattable" not in new_flags.split(","):
                parts = new_flags.split(",")
                parts.insert(parts.index("check") + 1 if "check" in parts else len(parts),
                             "formattable")
                new_flags = ",".join(parts)

            new_line = "\t".join([src, mnt, new_type, mnt_flags, new_flags])
            if new_line != stripped:
                changes.append((mnt, stripped, new_line))
            out.append(new_line)

    if check_only:
        for mnt, old, new in changes:
            print("WOULD CHANGE %s:\n  - %s\n  + %s" % (mnt, old, new))
        return 0 if not changes else 1

    with open(path, "w") as fh:
        fh.write("\n".join(out) + "\n")

    for mnt, old, new in changes:
        print("changed %s:\n  - %s\n  + %s" % (mnt, old, new))
    if not changes:
        print("no changes (already transformed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
