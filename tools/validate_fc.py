#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Structural validation of an extracted file_context file.
#
# Why this exists: `sefcontext_compile` (libselinux) and `mkfs.erofs
# --file-contexts` both need a libselinux build, which Arch does not package and
# which we have not built. This checks the same failure modes that matter before
# mkfs: malformed lines, bad context syntax, duplicate paths with conflicting
# labels, and tree entries with no label at all.
#
# Usage: python3 tools/validate_fc.py <file_context> <tree-root> <device-prefix>

import os
import re
import sys

CTX = re.compile(r"^u:object_r:[A-Za-z0-9_]+:s0$")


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


def main():
    fc, tree, prefix = sys.argv[1], sys.argv[2], sys.argv[3]
    path_re = re.compile(r"^/[\w./\\+*@\[\]-]*$", re.ASCII)
    bad_syntax, bad_ctx, dupes = [], [], {}
    labels = {}

    for lineno, line in enumerate(open(fc), 1):
        line = line.rstrip("\n")
        if not line:
            continue
        parts = line.split(" ")
        if len(parts) != 2:
            bad_syntax.append((lineno, line))
            continue
        p, ctx = parts
        if not path_re.match(p):
            bad_syntax.append((lineno, line))
            continue
        if not CTX.match(ctx):
            bad_ctx.append((lineno, line))
            continue
        real = unescape(p)
        if real in labels and labels[real] != ctx:
            dupes.setdefault(real, {labels[real]}).add(ctx)
        labels[real] = ctx

    missing, missing_links = [], []
    for root, dirs, files in os.walk(tree):
        for name in dirs + files:
            full = os.path.join(root, name)
            rel = os.path.relpath(full, tree)
            dev = prefix.rstrip("/") + "/" + rel
            if dev in labels:
                continue
            (missing_links if os.path.islink(full) else missing).append(dev)

    print("%s: lines=%d labels=%d" % (fc, sum(1 for _ in open(fc)), len(labels)))
    print("  malformed lines: %d" % len(bad_syntax))
    for lineno, line in bad_syntax[:5]:
        print("    %d: %s" % (lineno, line))
    print("  bad contexts: %d" % len(bad_ctx))
    for lineno, line in bad_ctx[:5]:
        print("    %d: %s" % (lineno, line))
    print("  conflicting duplicates: %d" % len(dupes))
    for p, ctxs in list(dupes.items())[:5]:
        print("    %s -> %s" % (p, sorted(ctxs)))
    print("  real entries without a label: %d" % len(missing))
    for p in missing[:5]:
        print("    %s" % p)
    print("  symlinks without a label (dangling targets, informational): %d" % len(missing_links))
    for p in missing_links[:5]:
        print("    %s" % p)

    return 0 if not (bad_syntax or bad_ctx or dupes or missing) else 1


if __name__ == "__main__":
    sys.exit(main())
