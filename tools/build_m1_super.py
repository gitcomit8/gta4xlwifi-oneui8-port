#!/usr/bin/env python3
"""Pack the M1 super.img + disabled vbmeta images and verify the bundle.

Reads the erofs partition images built by tools/build_m1_bundle.py,
lays them out in the stock P610 super geometry, writes vbmeta.img and
vbmeta_samsung.img with verification disabled (flags 0x03, padded to the
stock partition sizes), then runs the static checks:
  - avbtool info_image: flags on both vbmeta images
  - lpdump: super layout
  - lpunpack: sha256 of each partition inside super == the built image
  - fsck.erofs: m1_debug props present in the packed system image
"""

import hashlib
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M1 = os.path.join(ROOT, "UN1CA/out/m1")

SUPER_SIZE = 6585057280
GROUP_SIZE = 6580862976
GROUP_NAME = "group_basic"
# stock partition image sizes (extracted from the P610 AP tarball)
VBMETA_SIZE = 9040
VBMETA_SAMSUNG_SIZE = 3408
PARTS = ["system", "vendor", "product", "odm"]


def log(m):
	print("[m1] " + m, flush=True)


def run(cmd, **kw):
	log("$ " + " ".join(cmd))
	return subprocess.run(cmd, check=True, **kw)


def sha256(path):
	h = hashlib.sha256()
	with open(path, "rb") as f:
		for chunk in iter(lambda: f.read(1 << 20), b""):
			h.update(chunk)
	return h.hexdigest()


def round_up(n, s=4096):
	return (n + s - 1) // s * s


def make_vbmeta(out, size):
	staged = out + ".staged"
	if os.path.exists(out):
		os.remove(out)
	run(["avbtool", "make_vbmeta_image", "--output", staged,
			"--algorithm", "NONE", "--flags", "0x03", "--rollback_index", "0"])
	# avbtool has no exact-size option; pad with zeros to the stock size
	with open(staged, "r+b") as f:
		f.truncate(size)
	os.replace(staged, out)
	log("%s = %d B" % (os.path.basename(out), os.path.getsize(out)))


def build_super(sizes):
	# --sparse keeps super.img in Android sparse format (as shipped in the
	# stock AP tarball) and avoids a second, raw 6 GiB copy on disk.
	cmd = ["lpmake", "--metadata-size", "65536", "--metadata-slots", "2",
			"--device", "super:%d" % SUPER_SIZE,
			"--group", "%s:%d" % (GROUP_NAME, GROUP_SIZE),
			"--sparse"]
	for p in PARTS:
		cmd += ["--partition", "%s:readonly:%d:%s" % (p, sizes[p], GROUP_NAME),
				"--image", "%s=%s" % (p, os.path.join(M1, p + ".img"))]
	out = os.path.join(M1, "super.img")
	if os.path.exists(out):
		os.remove(out)
	cmd += ["--output", out]
	run(cmd)
	log("super.img = %d B" % os.path.getsize(out))
	return out


def main():
	sizes, total = {}, 0
	for p in PARTS:
		img = os.path.join(M1, p + ".img")
		if not os.path.isfile(img):
			raise SystemExit("missing image: " + img)
		sizes[p] = round_up(os.path.getsize(img))
		total += sizes[p]
	log("partition sizes: " + ", ".join("%s=%.2f GiB" % (p, sizes[p] / 2**30) for p in PARTS))
	log("total %.2f GiB of %.2f GiB group budget"
			% (total / 2**30, GROUP_SIZE / 2**30))
	if total > GROUP_SIZE:
		raise SystemExit("images do not fit in group_basic")

	super_img = build_super(sizes)
	vbmeta = os.path.join(M1, "vbmeta.img")
	vbmeta_samsung = os.path.join(M1, "vbmeta_samsung.img")
	make_vbmeta(vbmeta, VBMETA_SIZE)
	make_vbmeta(vbmeta_samsung, VBMETA_SAMSUNG_SIZE)

	# ---- verification
	log("--- avbtool info_image")
	for img in (vbmeta, vbmeta_samsung):
		info = subprocess.run(["avbtool", "info_image", "--image", img],
				capture_output=True, text=True, check=True).stdout
		flags = [l for l in info.splitlines() if "Flags" in l]
		log("%s: %s" % (os.path.basename(img), "; ".join(flags).strip()))

	log("--- sparse header")
	with open(super_img, "rb") as f:
		magic = f.read(4)
	if magic != b"\x3a\xff\x26\xed":
		raise SystemExit("super.img is not an Android sparse image")
	log("super.img magic 3aff26ed (Android sparse), %d B"
			% os.path.getsize(super_img))

	tmp = os.path.join(M1, ".verify")
	shutil.rmtree(tmp, ignore_errors=True)
	os.makedirs(tmp)

	log("--- lpdump (raw copy of the sparse image, removed afterwards)")
	raw = os.path.join(tmp, "super.raw")
	run(["simg2img", super_img, raw], stdout=subprocess.DEVNULL)
	dump = subprocess.run(["lpdump", raw], capture_output=True,
			text=True, check=True)
	lines = [l for l in dump.stdout.splitlines()
			if any(k in l for k in ("Name:", "Size:", "Group:", "Slot"))]
	log("\n".join(lines[:24]))

	log("--- lpunpack round-trip (sha256 image vs super content)")
	# lpunpack refuses sparse input, so unpack from the raw copy above
	for p in PARTS:
		run(["lpunpack", "--partition=" + p, raw, tmp],
				stdout=subprocess.DEVNULL)
	os.remove(raw)
	for p in PARTS:
		extracted = os.path.join(tmp, p + ".img")
		built = os.path.join(M1, p + ".img")
		if sha256(extracted) != sha256(built):
			raise SystemExit("%s.img inside super differs from the built image" % p)
		log("%s.img inside super: sha256 match (%d B)"
				% (p, os.path.getsize(extracted)))
		if p != "system":
			os.remove(extracted)

	log("--- m1_debug props in packed system image (SAR path /system/build.prop)")
	sys_img = os.path.join(tmp, "system.img")
	ex = os.path.join(tmp, "sysroot")
	os.makedirs(ex)
	subprocess.run(["fsck.erofs", "--extract=" + ex, sys_img],
			stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	for rel in ("init", "bin", "system/bin/init", "system/build.prop",
			"vendor", "product", "odm", "data", "proc", "sys", "dev",
			"mnt", "metadata"):
		if not os.path.lexists(os.path.join(ex, rel)):
			raise SystemExit("missing SAR path: /" + rel)
	log("  SAR layout: /init /bin /system/bin/init /vendor /product /odm "
			"/data /proc /sys /dev /mnt /metadata present")
	prop = os.path.join(ex, "system/build.prop")
	hits = []
	with open(prop, "r", errors="surrogateescape") as f:
		body = f.read()
	for k in ("ro.debuggable=1", "ro.adb.secure=0", "persist.sys.usb.config=adb"):
		hits.append((k, k in body))
	for k, ok in hits:
		log("  %s: %s" % (k, "yes" if ok else "MISSING"))
	if not all(ok for _, ok in hits):
		raise SystemExit("m1_debug props missing from packed system image")
	shutil.rmtree(tmp, ignore_errors=True)

	log("--- artifact digests")
	with open(os.path.join(M1, "SHA256SUMS"), "w") as f:
		for name in ("boot.img", "system.img", "vendor.img", "product.img",
				"odm.img", "super.img", "vbmeta.img", "vbmeta_samsung.img"):
			p = os.path.join(M1, name)
			if os.path.isfile(p):
				d = sha256(p)
				f.write("%s  %s\n" % (d, name))
				log("  %s  %s" % (d[:16] + "...", name))


if __name__ == "__main__":
	main()
