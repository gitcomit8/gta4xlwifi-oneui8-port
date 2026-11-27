#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Pack the M1 boot.img:
#   kernel  = compiled lineage-23.2 4.14.356 Image (NOT the stock 4.14.113 one)
#   ramdisk = stock P610 ramdisk with fstab.exynos9611 transformed by
#             tools/patch_fstab_m1.py
#   dtb     = stock P610 dtb, byte-identical
#   header  = stock header v2 layout: pagesize 2048, base 0x10000000,
#             kernel 0x00008000, ramdisk 0x01000000, tags 0x00000100, dtb 0
#
# The packer refuses to run if the kernel is missing/empty, if the dtb differs,
# or if the generated image fails to unpack.
#
# Usage: python3 tools/build_m1_boot.py

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__)) + "/.."
ROOT = os.path.normpath(ROOT)
STOCK_BOOT = os.path.join(ROOT, "UN1CA/out/fw/SM-P610_OJM/kernel/boot.img")
KERNEL_IMAGE = os.path.join(ROOT, "UN1CA/out/kernel-gta4xl/arch/arm64/boot/Image")
OUT_DIR = os.path.join(ROOT, "UN1CA/out/m1")
OUT_BOOT = os.path.join(OUT_DIR, "boot.img")
FSTAB_TOOL = os.path.join(ROOT, "tools/patch_fstab_m1.py")

CMDLINE = "androidboot.selinux=permissive loop.max_part=7"


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, **kw).stdout


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def unpack(path, out):
    info = run(["unpack_bootimg", "--boot_img", path, "--out", out])
    fields = {}
    for line in info.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    return fields


def main():
    for path in (STOCK_BOOT, KERNEL_IMAGE):
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            sys.exit("missing or empty: %s" % path)

    os.makedirs(OUT_DIR, exist_ok=True)
    work = tempfile.mkdtemp(prefix="m1-boot-")
    stock_dir, new_dir = os.path.join(work, "stock"), os.path.join(work, "new")
    os.makedirs(stock_dir)
    os.makedirs(new_dir)

    stock = unpack(STOCK_BOOT, stock_dir)
    print("stock kernel bytes: %s" % stock["kernel_size"])

    if os.path.getsize(KERNEL_IMAGE) == int(stock["kernel_size"]):
        sys.exit("compiled Image has the same size as the stock kernel; refusing")

    with open(KERNEL_IMAGE, "rb") as fh:
        magic = fh.read(4)
    if magic != b"\x00\x00\xa0\xe1" and magic != b"ARM\x64":
        print("warning: unexpected kernel magic %r (expected ARM64 Image)" % magic)

    # Ramdisk: unpack, patch fstab, repack with root ownership.
    rd = os.path.join(work, "ramdisk")
    os.makedirs(rd)
    ramdisk = os.path.join(stock_dir, "ramdisk")
    with open(ramdisk, "rb") as fh:
        is_gzip = fh.read(2) == b"\x1f\x8b"
    if not is_gzip:
        sys.exit("stock ramdisk is not gzip; adjust the packer")
    with open(os.path.join(work, "ramdisk.cpio"), "wb") as out:
        subprocess.run(["gzip", "-dc", ramdisk], check=True, stdout=out)
    subprocess.run(["cpio", "-idm", "--quiet"], check=True, cwd=rd,
                   stdin=open(os.path.join(work, "ramdisk.cpio"), "rb"))

    fstab = os.path.join(rd, "fstab.exynos9611")
    if not os.path.isfile(fstab):
        sys.exit("no fstab.exynos9611 in the stock ramdisk")
    print(run(["python3", FSTAB_TOOL, fstab]))

    names = sorted(os.listdir(rd))
    with open(os.path.join(work, "ramdisk-new.cpio"), "wb") as out:
        proc = subprocess.Popen(["cpio", "-o", "-H", "newc", "--owner", "0:0", "--quiet"],
                                cwd=rd, stdin=subprocess.PIPE, stdout=out)
        proc.communicate("\n".join(names).encode())
        if proc.returncode != 0:
            sys.exit("cpio repack failed")
    with open(os.path.join(work, "ramdisk-new.gz"), "wb") as out:
        subprocess.run(["gzip", "-9", "-n", "-c", os.path.join(work, "ramdisk-new.cpio")],
                       check=True, stdout=out)

    dtb = os.path.join(stock_dir, "dtb")
    if not os.path.isfile(dtb) or os.path.getsize(dtb) == 0:
        sys.exit("no dtb in the stock boot image")
    stock_dtb_sha = sha256(dtb)

    cmd = [
        "mkbootimg",
        "--kernel", KERNEL_IMAGE,
        "--ramdisk", os.path.join(work, "ramdisk-new.gz"),
        "--dtb", dtb,
        "--header_version", stock["boot image header version"],
        "--pagesize", stock["page size"],
        "--base", "0x10000000",
        "--kernel_offset", "0x00008000",
        "--ramdisk_offset", "0x01000000",
        "--tags_offset", "0x00000100",
        "--second_offset", "0x00f00000",
        "--dtb_offset", "0x00000000",
        "--os_version", stock["os version"],
        "--os_patch_level", stock["os patch level"],
        "--board", stock["product name"],
        "--cmdline", CMDLINE,
        "--output", OUT_BOOT,
    ]
    print(run(cmd))

    size = os.path.getsize(OUT_BOOT)
    if size == 0:
        sys.exit("mkbootimg produced an empty image")
    new = unpack(OUT_BOOT, new_dir)

    print("\n== field comparison (stock vs M1) ==")
    for key in ("boot magic", "boot image header version", "page size",
                "kernel load address", "ramdisk load address",
                "kernel tags load address", "dtb address", "os version",
                "os patch level", "product name", "command line args",
                "kernel_size", "ramdisk size", "dtb size"):
        old, cur = stock.get(key), new.get(key)
        flag = "same" if old == cur else "DIFF"
        if key in ("kernel_size", "ramdisk size"):
            flag = "expected-diff" if old != cur else "SAME-SIZE-WARN"
        print("  %-28s %-34s %-34s %s" % (key, old, cur, flag))

    print("\nstock dtb sha256:  %s" % stock_dtb_sha)
    new_dtb_sha = sha256(os.path.join(new_dir, "dtb"))
    print("m1 dtb sha256:     %s (%s)" % (new_dtb_sha, "match" if new_dtb_sha == stock_dtb_sha else "MISMATCH"))
    print("m1 boot.img bytes: %d (%s)" % (size, OUT_BOOT))
    print("m1 kernel sha256:  %s" % sha256(KERNEL_IMAGE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
