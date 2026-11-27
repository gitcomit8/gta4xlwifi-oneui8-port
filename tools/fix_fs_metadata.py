#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Normalise fs_config / file_context files produced by tools/extract_fw_offline.py.
#
# P610/P620 system.img are system-as-root: the image root holds /bin -> /system/bin
# style symlinks plus a real system/ subtree. So the correct fc path for a file at
# mount-relative "system/build.prop" is "/system/build.prop", and for a root-level
# "acct" it is "/acct".
#
# This script:
#   1. undoes an earlier mistaken "/system" prefixing by testing the extracted tree
#   2. strips trailing slashes (selabel treats "p/" and "p" differently)
#   3. dedupes (os.walk reached some dirs twice via symlinks)
#   4. fills empty contexts for root-level symlinks from their resolved target
#
# Run as root: sudo python3 tools/fix_fs_metadata.py

import glob
import os

FW_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "..", "UN1CA", "out", "fw"))


def unescape(p):
    out, i = [], 0
    while i < len(p):
        if p[i] == "\\" and i + 1 < len(p):
            out.append(p[i + 1])
            i += 2
        else:
            out.append(p[i])
            i += 1
    return "".join(out)


def escape(p):
    out = []
    for ch in p:
        if ch in ".+[]*":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def invert_system_path(fw, spath):
    """Map a wrongly prefixed path back using the extracted tree."""
    root = os.path.join(fw, "system")
    if spath.startswith("/system/"):
        candidate = spath[len("/system/"):]
        if os.path.lexists(os.path.join(root, candidate)):
            return "/" + candidate
    return spath


def read_fc(path):
    entries = []
    for line in open(path):
        line = line.rstrip("\n")
        if not line.strip():
            continue
        p, _, ctx = line.partition(" ")
        entries.append([p, ctx.strip()])
    return entries


def write_fc(path, entries):
    lines = sorted({"%s %s" % (escape(p), c) for p, c in entries if c})
    with open(path, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    return len(lines)


def fill_symlink_contexts(fw, partition, entries):
    ctx = {p: c for p, c in entries if c}
    root = os.path.join(fw, partition)
    filled, unresolved = 0, []
    for item in entries:
        if item[1]:
            continue
        p = item[0]
        rel = p[len("/" + partition):] if p.startswith("/" + partition) else p
        fs_path = os.path.join(root, rel.lstrip("/"))
        try:
            target = os.readlink(fs_path)
        except OSError:
            unresolved.append(p)
            continue
        tgt = os.path.normpath(target) if target.startswith("/") else None
        if tgt in ctx:
            item[1] = ctx[tgt]
            filled += 1
        else:
            unresolved.append(p)
    return filled, unresolved


def fix_fs_config(fw, partition):
    path = os.path.join(fw, "fs_config-%s" % partition)
    out, seen = [], set()
    for line in open(path):
        line = line.rstrip("\n")
        if not line.strip():
            continue
        fields = line.split(" ")
        spath, rest = fields[0], " ".join(fields[1:])
        if partition == "system":
            if spath.startswith("system/"):
                cand = spath[len("system/"):]
                if os.path.lexists(os.path.join(fw, "system", cand)):
                    spath = cand
        if spath.endswith("/") and spath != "/":
            spath = spath.rstrip("/")
        new = (spath + " " + rest).strip()
        if new in seen:
            continue
        seen.add(new)
        out.append(new)
    out.sort()
    with open(path, "w") as fh:
        fh.write("\n".join(out) + "\n")
    return len(out)


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise SystemExit("run as root: sudo python3 tools/fix_fs_metadata.py")

    for fw in sorted(glob.glob(os.path.join(FW_ROOT, "SM-*"))):
        for fc in sorted(glob.glob(os.path.join(fw, "file_context-*"))):
            partition = os.path.basename(fc).split("-", 1)[1]
            entries = read_fc(fc)
            if partition == "system":
                for item in entries:
                    item[0] = invert_system_path(fw, unescape(item[0]))
            else:
                for item in entries:
                    item[0] = unescape(item[0])
            for item in entries:
                if item[0].endswith("/") and item[0] != "/":
                    item[0] = item[0].rstrip("/")
            filled, unresolved = fill_symlink_contexts(fw, partition, entries)
            n = write_fc(fc, entries)
            print("%s/%s: %d entries, filled %d, unresolved %d %s" % (
                os.path.basename(fw), os.path.basename(fc), n, filled,
                len(unresolved), unresolved[:4]))
        for cfg in sorted(glob.glob(os.path.join(fw, "fs_config-*"))):
            partition = os.path.basename(cfg).split("-", 1)[1]
            n = fix_fs_config(fw, partition)
            print("%s/%s: %d entries" % (os.path.basename(fw),
                                         os.path.basename(cfg), n))
