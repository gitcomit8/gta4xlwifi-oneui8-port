#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Standalone replacement for UN1CA scripts/extract_fw.sh.
#
# Why: upstream extract_fw needs (a) a FOTA version lookup, which answers
# AccessDenied from this host, and (b) every UN1CA host tool to be built from
# empty submodules before any util can even be sourced. Both are unnecessary
# here: the firmware tars are already in ./stock and all extraction tools are
# installed system-wide.
#
# Output layout is identical to upstream out/fw/<MODEL>_<CSC>/:
#   <partition>/            extracted tree
#   fs_config-<partition>   "<path> <uid> <gid> <mode> capabilities=0x0"
#   file_context-<partition> "<escaped path> <selinux context>"
#   os_partitions_metadata.txt
#   kernel/<image>, <image>_metadata.txt
#   avb/vbmeta.img, avb/vbmeta_patched.img
#   .extracted
#
# Run as root: sudo python3 tools/extract_fw_offline.py SM-P620/OXM SM-P610/OJM

import os
import re
import shutil
import subprocess
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__)) + "/../UN1CA"
SRC = os.path.normpath(SRC)
ODIN_DIR = os.path.join(SRC, "out", "odin")
FW_DIR = os.path.join(SRC, "out", "fw")

KERNEL_IMAGES = ["boot.img", "dt.img", "dtbo.img", "init_boot.img", "vendor_boot.img", "recovery.img"]
OS_PARTITIONS = ["system", "vendor", "product", "system_ext", "odm",
                 "vendor_dlkm", "odm_dlkm", "system_dlkm"]
ESCAPE = str.maketrans({".": r"\.", "+": r"\+", "[": r"\[", "]": r"\]", "*": r"\*"})


def log(msg):
    print(msg, flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw).stdout


def tar_has(tar, name):
    return subprocess.run(["tar", "tf", tar, name],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def extract_from_tar(tar, name, outdir):
    """Extract name / name.ext4 / name.lz4 from tar into outdir, decompressing."""
    dst = os.path.join(outdir, name)
    for entry in (name, name + ".ext4", name + ".lz4"):
        if not tar_has(tar, entry):
            continue
        log("  - Extracting %s..." % entry)
        run(["tar", "xf", tar, "-C", outdir, entry])
        src = os.path.join(outdir, entry)
        if entry.endswith(".lz4"):
            log("  - Decompressing %s..." % entry)
            run(["lz4", "-d", "--rm", src, dst])
        elif entry.endswith(".ext4"):
            os.rename(src, dst)
        return dst
    return None


def unsparse(path):
    """Return path to a raw image, converting Android sparse images in place."""
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic == b"\x3a\xff\x26\xed":
        log("  - Unsparsing %s..." % os.path.basename(path))
        tmp = path + ".raw"
        run(["simg2img", path, tmp])
        os.replace(tmp, path)
    return path


def fs_type(path):
    with open(path, "rb") as fh:
        fh.seek(1080)
        if fh.read(2) == b"\x53\xef":
            return "ext4"
        fh.seek(1024)
        magic = fh.read(4)
        if magic == b"\x10\x20\xf5\xf2":
            return "f2fs"
        if magic == b"\xe2\xe1\xf5\xe0":
            return "erofs"
    return None


def write_super_metadata(super_img, fwdir):
    dump = run(["lpdump", super_img])
    group_names = []
    for line in dump.splitlines():
        m = re.match(r"\s+Group:\s*(\S+)", line)
        if m:
            g = re.sub(r"_[ab]$", "", m.group(1))
            if g not in group_names:
                group_names.append(g)
    group = group_names[0] if group_names else ""

    sizes = [int(m.group(1)) for m in re.finditer(r"Maximum size:\s*(\d+)", dump)]
    part_names = []
    for line in dump.splitlines():
        m = re.match(r"\s+Name:\s*(\S+)", line)
        if m:
            n = re.sub(r"_[ab]$", "", m.group(1))
            if n not in ("default", group) and n not in part_names:
                part_names.append(n)

    with open(os.path.join(fwdir, "os_partitions_metadata.txt"), "w") as fh:
        fh.write("use_dynamic_partitions=true\n")
        if "virtual_ab" in dump:
            fh.write("virtual_ab=true\n")
        fh.write("super_partition_size=%d\n" % os.path.getsize(super_img))
        fh.write("super_partition_group=%s\n" % group)
        if sizes:
            fh.write("super_%s_group_size=%d\n" % (group, max(sizes)))
        fh.write("super_%s_partition_list=%s\n" % (group, " ".join(part_names)))
    return group, part_names, "virtual_ab" in dump


def store_kernel_metadata(fwdir, name):
    path = os.path.join(fwdir, "kernel", name)
    meta = os.path.join(fwdir, name + "_metadata.txt")
    if os.path.exists(meta):
        os.remove(meta)
    lines = []
    if subprocess.run(["avbtool", "info_image", "--image", path],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        lines.append("partition_size=%d" % os.path.getsize(path))
    if name in ("boot.img", "recovery.img"):
        info = run(["unpack_bootimg", "--boot_img", path, "--out", tempfile.mkdtemp()])
        keys = {
            "command line args": "cmdline",
            "dtb address": "dtb_offset",
            "header version": "header_version",
            "kernel load address": "kernel_offset",
            "kernel tags load address": "tags_offset",
            "os patch level": "os_patch_level",
            "os version": "os_version",
            "page size": "pagesize",
            "product name": "board",
            "ramdisk load address": "ramdisk_offset",
        }
        for line in info.splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k = k.strip()
            if k in keys:
                v = v.strip()
                if keys[k] == "dtb_offset":
                    v = v.replace(" ", "")
                lines.append("%s=%s" % (keys[k], v))
    if lines:
        with open(meta, "w") as fh:
            fh.write("\n".join(lines) + "\n")


def generate_metadata(mnt, partition, fwdir, uid, gid):
    """Replicates extract_fw's fs_config/file_context generation and path normalisation."""
    fs_lines, fc_lines = [], []
    for root, dirs, files in os.walk(mnt):
        dirs.sort()
        for entry in ["."] + sorted(dirs) + sorted(files):
            full = os.path.normpath(os.path.join(root, entry)) if entry != "." else root
            st = os.lstat(full)
            rel = full[len(mnt):] or "/"
            try:
                ctx = os.getxattr(full, "security.selinux").rstrip(b"\x00").decode()
            except OSError:
                ctx = ""
            if partition == "system":
                fc_path = (rel + "/") if rel != "/" else "/"
                fs_path = rel.lstrip("/") or ""
            else:
                fc_path = "/" + partition + (rel if rel != "/" else "")
                fs_path = partition + (rel if rel != "/" else "")
            fs_lines.append("%s %d %d %o capabilities=0x0" % (fs_path, st.st_uid, st.st_gid, st.st_mode))
            fc_lines.append("%s %s" % (fc_path, ctx))

    # The original escapes after writing; keep the same result.
    fc_lines = [re.sub(r"([.+\[\]*])", r"\\\1", l) for l in fc_lines]

    with open(os.path.join(fwdir, "fs_config-%s" % partition), "w") as fh:
        fh.write("\n".join(sorted(fs_lines)) + "\n")
    with open(os.path.join(fwdir, "file_context-%s" % partition), "w") as fh:
        fh.write("\n".join(sorted(fc_lines)) + "\n")


def extract_partition(img, partition, fwdir, uid, gid):
    mnt = tempfile.mkdtemp(prefix="fw-%s-" % partition)
    kind = fs_type(img)
    if kind == "erofs":
        run(["mount", "-t", "erofs", "-o", "loop,ro", img, mnt])
    else:
        run(["mount", "-o", "loop,ro", img, mnt])
    try:
        log("  - Copying %s (%s)..." % (partition, kind))
        dest = os.path.join(fwdir, partition)
        os.makedirs(dest, exist_ok=True)
        run(["cp", "-a", "-T", mnt, dest])
        run(["chown", "-hR", "%d:%d" % (uid, gid), dest])
        lost = os.path.join(dest, "lost+found")
        if os.path.isdir(lost):
            shutil.rmtree(lost)
        log("  - Generating fs_config/file_context for %s..." % partition)
        generate_metadata(mnt, partition, fwdir, uid, gid)
    finally:
        subprocess.run(["umount", mnt], check=False)
        os.rmdir(mnt)


def process(spec):
    model, csc = spec.split("/")
    odin = os.path.join(ODIN_DIR, "%s_%s" % (model, csc))
    fwdir = os.path.join(FW_DIR, "%s_%s" % (model, csc))
    build = ""
    marker = os.path.join(odin, ".downloaded")
    if os.path.exists(marker):
        build = open(marker).read().strip()

    ap = next((os.path.join(odin, f) for f in sorted(os.listdir(odin))
               if f.startswith("AP_") and build and f.startswith("AP_" + build)), None)
    bl = next((os.path.join(odin, f) for f in sorted(os.listdir(odin))
               if f.startswith("BL_") and build and f.startswith("BL_" + build)), None)
    if not ap:
        sys.exit("no AP_%s*.md5 in %s" % (build, odin))

    log("- Processing %s firmware with %s CSC (build %s)" % (model, csc, build))
    if os.path.isdir(fwdir):
        shutil.rmtree(fwdir)
    os.makedirs(os.path.join(fwdir, "kernel"), exist_ok=True)
    os.makedirs(os.path.join(fwdir, "avb"), exist_ok=True)
    uid, gid = int(os.environ.get("SUDO_UID", os.getuid())), int(os.environ.get("SUDO_GID", os.getgid()))

    log("- Extracting kernel binaries")
    for name in KERNEL_IMAGES:
        img = extract_from_tar(ap, name, fwdir)
        if not img:
            continue
        target = os.path.join(fwdir, "kernel", name)
        os.replace(img, target)
        store_kernel_metadata(fwdir, name)

    log("- Extracting OS partitions")
    super_img = extract_from_tar(ap, "super.img", fwdir)
    if super_img:
        unsparse(super_img)
        group, parts, vab = write_super_metadata(super_img, fwdir)
        log("  - Unpacking super.img (%s, virtual_ab=%s)" % (group, vab))
        for p in parts:
            if vab:
                run(["lpunpack", "-p", p + "_a", super_img, fwdir])
                os.replace(os.path.join(fwdir, p + "_a.img"), os.path.join(fwdir, p + ".img"))
            else:
                run(["lpunpack", "-p", p, super_img, fwdir])
        os.remove(super_img)
    else:
        for p in OS_PARTITIONS:
            img = extract_from_tar(ap, p + ".img", fwdir)
            if img:
                unsparse(img)
                with open(os.path.join(fwdir, "os_partitions_metadata.txt"), "a") as fh:
                    fh.write("%s_size=%d\n" % (p, os.path.getsize(img)))

    meta = os.path.join(fwdir, "os_partitions_metadata.txt")
    partitions = OS_PARTITIONS
    if os.path.exists(meta):
        for line in open(meta):
            if "_partition_list=" in line:
                partitions = line.split("=", 1)[1].split()

    for p in partitions:
        img = os.path.join(fwdir, p + ".img")
        if not os.path.exists(img):
            continue
        extract_partition(img, p, fwdir, uid, gid)
        os.remove(img)

    log("- Extracting AVB binaries")
    vbmeta = extract_from_tar(ap, "vbmeta.img", fwdir)
    if not vbmeta and bl:
        vbmeta = extract_from_tar(bl, "vbmeta.img", fwdir)
    if vbmeta:
        os.replace(vbmeta, os.path.join(fwdir, "avb", "vbmeta.img"))
        patched = os.path.join(fwdir, "avb", "vbmeta_patched.img")
        shutil.copy2(os.path.join(fwdir, "avb", "vbmeta.img"), patched)
        # Same byte flip as upstream: flags = 0x03 (disable verification + verity).
        with open(patched, "r+b") as fh:
            fh.seek(123)
            fh.write(b"\x03")

    with open(os.path.join(fwdir, ".extracted"), "w") as fh:
        fh.write(build)
    log("- Done: %s" % fwdir)


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("run as root (sudo) so partition mounts and xattrs are readable")
    specs = sys.argv[1:] or ["SM-P620/OXM", "SM-P610/OJM"]
    for spec in specs:
        process(spec)
