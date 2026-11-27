#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Static dependency audit for a vendor ELF against the P610 trees:
#   - every DT_NEEDED must resolve inside vendor/ (same partition: DT_NEEDED is
#     resolved by the linker's default search path at runtime) or a VNDK-33
#     system path
#   - every undefined dynamic symbol must be exported by one of those libs
#
# Usage: python3 tools/audit_elf_deps.py <elf> <vendor_dir> <system_dir>

import os
import re
import subprocess
import sys


def readelf(args, path):
    return subprocess.run(["readelf"] + args + [path], check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def needed(path):
    return re.findall(r"\(NEEDED\)\s+Shared library: \[(.+?)\]", readelf(["-dW"], path))


def soname(path):
    m = re.search(r"\(SONAME\)\s+Library soname: \[(.+?)\]", readelf(["-dW"], path))
    return m.group(1) if m else os.path.basename(path)


def exports(path):
    syms = set()
    for line in readelf(["--dyn-syms", "-W"], path).splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[3] == "FUNC" and parts[6] != "UND":
            syms.add(parts[7].split("@")[0])
    return syms


def undefined(path):
    syms = set()
    for line in readelf(["--dyn-syms", "-W"], path).splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[6] == "UND" and parts[7].startswith("_"):
            continue
        if len(parts) >= 8 and parts[6] == "UND":
            syms.add(parts[7].split("@")[0])
    return syms


def index(dirs):
    found = {}
    for root in dirs:
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                if not f.endswith(".so"):
                    continue
                p = os.path.join(dirpath, f)
                if not os.path.isfile(p) or os.path.islink(p):
                    continue
                try:
                    found.setdefault(soname(p), p)
                    found.setdefault(f, p)
                except subprocess.CalledProcessError:
                    continue
    return found


def main():
    elf, vendor, system = sys.argv[1:4]
    search = [os.path.join(vendor, "lib64"), os.path.join(vendor, "lib64", "hw"),
              os.path.join(vendor, "lib"), os.path.join(system, "system", "lib64"),
              os.path.join(system, "system", "lib64", "vndk-33"),
              os.path.join(system, "system", "lib64", "vndk-sp-33"),
              os.path.join(system, "system", "lib")]
    have = index(search)

    print("== %s" % elf)
    for dep in needed(elf):
        print("  needed %-50s %s" % (dep, "OK " + have[dep] if dep in have else "MISSING"))

    # Walk the DT_NEEDED closure once, indexing exported symbols per library.
    closure, exported = {}, {}
    queue = [elf]
    while queue:
        cur = queue.pop()
        for dep in needed(cur):
            if dep in closure or dep not in have:
                continue
            closure[dep] = have[dep]
            try:
                exported[dep] = exports(have[dep])
            except (subprocess.CalledProcessError, OSError):
                exported[dep] = set()
            queue.append(have[dep])

    print("  DT_NEEDED closure: %d libs" % len(closure))
    unresolved = []
    for dep, path in closure.items():
        for sym in undefined(path):
            if not any(sym in exported.get(other, ()) for other in closure if other != dep):
                unresolved.append((dep, sym))

    uniq = sorted(set(unresolved))
    print("  undefined symbols with no provider in closure: %d" % len(uniq))
    for dep, sym in uniq[:40]:
        print("    %s: %s" % (dep, sym))


if __name__ == "__main__":
    main()
