#!/usr/bin/env python3
"""M1 fix: /dev/loop-control must exist before apexd-bootstrap.

Symptom on SM-P610 (4.14 kernel, loop built in): "loop: module loaded" is
logged early, but /dev/loop-control never appears (ueventd started right
before apexd-bootstrap, no devnode replay), so apexd-bootstrap waits 20002ms
for /dev/loop-control (ENOENT) and init reboots with
"bootloader,bootstrap-apexd-failed".

Two idempotent edits:
	part system: insert a blocking `exec` right before
		`exec_start apexd-bootstrap` in system/etc/init/hw/init.rc. It waits
		up to 3s for /dev/loop-control and otherwise mknods it using the
		major:minor from /sys/class/misc/loop-control/dev (default 10:237).
	part vendor: create an empty etc/ueventd.rc if missing, so ueventd's
		`import /vendor/etc/ueventd.rc` does not fail to open it.

Usage:
	python3 tools/patch_init_loopctl_m1.py --part system
	python3 tools/patch_init_loopctl_m1.py --part vendor
"""

import argparse
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, "UN1CA/out/m1/work")

MARKER = "M1_LOOPCTL:"
ANCHOR = "exec_start apexd-bootstrap"

# One sh -c argument. No double quotes inside (init uses " for grouping) and
# no ${...} (init property expansion); $(...) passes through to sh untouched.
SCRIPT = (
	"if [ -e /dev/loop-control ]; then exit 0; fi; "
	"for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 "
	"21 22 23 24 25 26 27 28 29 30; do "
	"[ -e /dev/loop-control ] && exit 0; sleep 0.1; done; "
	"d=$(cat /sys/class/misc/loop-control/dev 2>/dev/null); "
	"if [ -z $d ]; then d=10:237; fi; "
	"mknod /dev/loop-control c $(echo $d | cut -d: -f1) "
	"$(echo $d | cut -d: -f2); chmod 0600 /dev/loop-control; exit 0"
)

BLOCK = [
	"\t# %s loop driver is loaded early, but /dev/loop-control is often\n"
	"\t# absent when apexd runs -> apexd-bootstrap times out (ENOENT) and\n"
	"\t# init reboots with \"bootstrap-apexd-failed\". Wait, then mknod.\n"
	% MARKER,
	"\texec u:r:init:s0 -- /system/bin/sh -c \"%s\"\n" % SCRIPT,
]


def log(msg):
	print("[m1] " + msg, flush=True)


def patch_system():
	rc = os.path.join(WORK, "system/system/etc/init/hw/init.rc")
	if not os.path.isfile(rc):
		raise SystemExit("missing init.rc: " + rc)
	with open(rc, "r", errors="surrogateescape") as f:
		lines = f.readlines()
	if any(MARKER in l for l in lines):
		log("init.rc: M1_LOOPCTL already present, unchanged")
		return
	for i, line in enumerate(lines):
		if line.strip() == ANCHOR:
			lines[i:i] = BLOCK
			break
	else:
		raise SystemExit("anchor not found in init.rc: " + ANCHOR)
	with open(rc, "w", errors="surrogateescape") as f:
		f.writelines(lines)
	log("init.rc: inserted M1_LOOPCTL exec before " + ANCHOR)


def patch_vendor():
	p = os.path.join(WORK, "vendor/etc/ueventd.rc")
	if os.path.exists(p):
		log("ueventd.rc: present, unchanged")
		return
	open(p, "w").close()
	log("ueventd.rc: created empty")


def main():
	ap = argparse.ArgumentParser()
	ap.add_argument("--part", required=True, choices=("system", "vendor"))
	args = ap.parse_args()
	patch_system() if args.part == "system" else patch_vendor()


if __name__ == "__main__":
	main()
