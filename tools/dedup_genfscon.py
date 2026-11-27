#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Deduplicate (fstype, path) genfscon rules across CIL files in load order.

secilc rejects a second genfscon for the same filesystem + path. The Android
policy bundle (plat + system_ext + product + vendor, plus the plat genfs
addenda) is normally de-duplicated by the platform build; the M1 bundle mixes
an A16 platform with an A13 vendor, so both can carry the same rule.

Load order is argv order. The first occurrence of a (fstype, path) key is kept;
every later occurrence in a later file is commented out with
"; M1_DUP_GENFSCON: " in front of the original line.

Each modified file is backed up once as <file>.genfs.bak (an existing backup is
never overwritten, so re-runs keep the pristine copy).

Usage: python3 tools/dedup_genfscon.py [--check] <cil> [<cil> ...]
"""

import os
import re
import sys

GENFSCON = re.compile(r'^[ \t]*\(genfscon[ \t]+(\S+)[ \t]+("?)([^"\s]+)\2')


def key_of(line):
	m = GENFSCON.match(line)
	if not m:
		return None
	return (m.group(1), m.group(3))


def main():
	argv = [a for a in sys.argv[1:] if a != "--check"]
	check = "--check" in sys.argv[1:]
	if not argv:
		raise SystemExit(__doc__)

	seen = {}
	per_file = []
	total_dups = 0
	for path in argv:
		with open(path, "r", errors="surrogateescape") as f:
			lines = f.readlines()
		out, dups = [], 0
		for line in lines:
			k = key_of(line)
			if k is None:
				out.append(line)
				continue
			if k in seen:
				dups += 1
				out.append("; M1_DUP_GENFSCON: " + line.lstrip("\t "))
			else:
				seen[k] = path
				out.append(line)
		per_file.append((path, lines, out, dups))
		total_dups += dups

	for path, lines, out, dups in per_file:
		print("%-70s %5d genfscon, %4d duplicate(s)" % (
			os.path.basename(path),
			sum(1 for l in lines if key_of(l)),
			dups))

	if check:
		print("[check] %d duplicate(s) would be commented out" % total_dups)
		return 0

	for path, lines, out, dups in per_file:
		if not dups:
			continue
		bak = path + ".genfs.bak"
		if not os.path.exists(bak):
			os.replace(path, bak)
			print("backup: " + bak)
		with open(path, "w", errors="surrogateescape") as f:
			f.writelines(out)
		print("rewrote: %s (%d duplicate(s) commented)" % (path, dups))

	print("total duplicates commented: %d" % total_dups)
	return 0


if __name__ == "__main__":
	sys.exit(main())
