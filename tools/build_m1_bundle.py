#!/usr/bin/env python3
"""Build the M1 (permissive, boot-to-launcher) image bundle for SM-P610.

Stages the extracted partitions, applies the M1 patches that
UN1CA/target/gta4xlwifi/patches/* declare, assigns ownership from
fs_config-<part> and SELinux labels from file_context-<part> as real
security.selinux xattrs on the staged trees, and builds one erofs image per
partition. The system image is packed from its System-as-Root tree
(/init -> /system/bin/init, payload under /system), never from the payload
directory alone.

Must run as root (chown/chmod/setxattr on the staged trees).

Usage:
	python3 tools/build_m1_bundle.py --stage all
	python3 tools/build_m1_bundle.py --stage system
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, "UN1CA/out/fw")
WORK = os.path.join(ROOT, "UN1CA/out/m1/work")
OUT = os.path.join(ROOT, "UN1CA/out/m1")

# partition -> (firmware tree, subdir, default SELinux context)
# system is System-as-Root: the image root is the extracted system/ tree
# (/init -> /system/bin/init, /bin -> /system/bin, mount-point dirs for
# vendor/product/odm/data/...), with the real payload under system/system.
# P610's fstab mounts this image at /, so the rootfs layer, not the payload,
# is the mkfs.erofs source.
PARTS = {
	"system": ("SM-P620_OXM", "system", "u:object_r:system_file:s0"),
	"product": ("SM-P620_OXM", "product", "u:object_r:system_file:s0"),
	"vendor": ("SM-P610_OJM", "vendor", "u:object_r:vendor_file:s0"),
	"odm": ("SM-P610_OJM", "odm", "u:object_r:vendor_file:s0"),
}

# Partitions whose fs_config/file_context paths are already relative to the
# image root. For the others the entries are prefixed with the partition name
# (/vendor/foo) and that prefix has to be stripped; SAR system entries are
# already /system/foo, /init, /data, ... and must be kept verbatim.
SAR_PARTS = {"system"}


def log(msg):
	print("[m1] " + msg, flush=True)


def run(cmd, **kw):
	log("$ " + " ".join(cmd) if isinstance(cmd, list) else cmd)
	subprocess.run(cmd, check=True, **kw)


# ---------------------------------------------------------------- staging
def stage(part):
	src_tree, sub, _ = PARTS[part]
	src = os.path.join(FW, src_tree, sub)
	dst = os.path.join(WORK, part)
	if not os.path.isdir(src):
		raise SystemExit("missing source tree: " + src)
	if os.path.isdir(dst):
		log("staged tree already present: " + dst)
		return dst
	os.makedirs(WORK, exist_ok=True)
	log("staging %s -> %s" % (src, dst))
	run(["rsync", "-aH", "--numeric-ids", src + "/", dst + "/"])
	return dst


# ---------------------------------------------------------------- patches
def set_prop(path, key, value):
	"""Replace key= in a prop file, or append it. Creates nothing."""
	if not os.path.isfile(path):
		log("  ! prop file missing, skipped: " + path)
		return False
	with open(path, "r", errors="surrogateescape") as f:
		lines = f.readlines()
	pat = re.compile(r"^\s*" + re.escape(key) + r"=")
	out, done = [], False
	for line in lines:
		if pat.match(line):
			if done:
				continue
			out.append("%s=%s\n" % (key, value))
			done = True
		else:
			out.append(line)
	if not done:
		out.append("%s=%s\n" % (key, value))
	with open(path, "w", errors="surrogateescape") as f:
		f.writelines(out)
	return True


def patch_props(part):
	d = os.path.join(WORK, part)
	if part == "system":
		# SAR root: the payload prop is /system/build.prop; the other two
		# names only match when the tree was staged the old, payload-only way
		for p in ("system/build.prop", "build.prop", "etc/build.prop"):
			f = os.path.join(d, p)
			if os.path.isfile(f):
				for k, v in (("ro.debuggable", "1"),
						("persist.sys.usb.config", "mtp,adb")):
					set_prop(f, k, v)
				log("  props: %s <- m1_debug trio" % p)
	elif part == "vendor":
		f = os.path.join(d, "build.prop")
		for k, v in (("ro.vendor.api_level", "33"), ("ro.board.api_level", "33")):
			set_prop(f, k, v)
		log("  props: vendor/build.prop <- api_level 33")
	elif part == "product":
		for p in ("etc/build.prop", "build.prop"):
			f = os.path.join(d, p)
			if os.path.isfile(f):
				set_prop(f, "ro.product.first_api_level", "29")
				log("  props: %s <- first_api_level 29" % p)


def patch_vendor_vintf():
	man = os.path.join(WORK, "vendor/etc/vintf/manifest.xml")
	if not os.path.isfile(man):
		log("  ! vendor manifest missing")
		return
	with open(man, "r", errors="surrogateescape") as f:
		txt = f.read()
	before = txt
	txt = txt.replace('type="device" target-level="4">',
			'type="device" target-level="5">')
	if "<kernel target-level" not in txt:
		txt = re.sub(r"</manifest>\s*$", '\t<kernel target-level="5"/>\n</manifest>\n', txt)
	with open(man, "w", errors="surrogateescape") as f:
		f.write(txt)
	log("  vendor manifest: %s (target-level 5)" % ("changed" if txt != before else "already ok"))
	# bump_audio is not idempotent: it insists on finding exactly one 5.0 entry
	with open(man, "r", errors="surrogateescape") as f:
		txt = f.read()
	missing = [h for h in ("android.hardware.audio", "android.hardware.audio.effect")
			if not re.search(r"<name>" + re.escape(h) + r"</name>\s*(?:<[^/][^>]*>[^<]*</[^>]+>\s*)*?<version>6\.0</version>", txt)]
	if missing:
		bump = os.path.join(ROOT, "UN1CA/target/gta4xlwifi/patches/audio_vintf/bump_audio.py")
		run(["python3", bump, man])
	else:
		log("  audio/audio.effect already at 6.0")


def patch_matrix():
	# SAR root: the device matrix lives at /system/etc/vintf inside the image
	mx = os.path.join(WORK, "system/system/etc/vintf/compatibility_matrix.device.xml")
	if not os.path.isfile(mx):
		log("  ! device compatibility matrix missing")
		return
	tool = os.path.join(ROOT, "tools/vintf_optional.py")
	run(["python3", tool, mx, "vendor.samsung.hardware.sysinput"])


def patch_fstab():
	fs = os.path.join(WORK, "vendor/etc/fstab.exynos9611")
	if not os.path.isfile(fs):
		log("  ! vendor fstab missing")
		return
	run(["python3", os.path.join(ROOT, "tools/patch_fstab_m1.py"), fs])


def patch_init_loopctl(part):
	# /dev/loop-control before apexd-bootstrap (init.rc) + empty ueventd.rc
	run(["python3", os.path.join(ROOT, "tools/patch_init_loopctl_m1.py"),
			"--part", part])


# ---------------------------------------------------------------- metadata
def parse_fs_config(part):
	"""fs_config-<part>: path uid gid mode capabilities=0x0 (paths without /)."""
	sar = part in SAR_PARTS
	path = os.path.join(FW, PARTS[part][0], "fs_config-" + part)
	entries = {}
	with open(path, "r", errors="surrogateescape") as f:
		for raw in f:
			# the root entry has an empty path in fs_config format, so after
			# extraction it reads "0 0 40755 capabilities=0x0" (or starts
			# with whitespace): path uid gid mode with the path dropped
			line = raw.strip()
			if not line or line.startswith("#"):
				continue
			fields = line.split()
			if len(fields) < 4:
				continue
			nopath = raw[:1] in (" ", "\t") or fields[3].startswith("capabilities=")
			if nopath:
				p = "/"
				uid, gid, mode = int(fields[0]), int(fields[1]), int(fields[2], 8)
				entries[p] = (uid, gid, mode)
				continue
			p = "/" + fields[0].lstrip("/")
			# vendor/odm/product entries are prefixed with the partition
			# name; SAR system entries already carry their full path
			if not sar:
				if p == "/" + part:
					p = "/"
				elif p.startswith("/" + part + "/"):
					p = p[len(part) + 1:]
			entries[p] = (int(fields[1]), int(fields[2]), int(fields[3], 8))
	return entries


LITERAL_RE = re.compile(r"[.^$*+?()\[\]{}|\\]")


def literal_prefix(regex):
	m = LITERAL_RE.search(regex)
	return regex[:m.start()] if m else regex


class Labeler:
	"""Partition-relative file_contexts matcher, xattr applicator."""

	FLAG_RE = re.compile(r"^(-[a-zA-Z]*|<<none>>)\s+")

	def __init__(self, part, default_ctx):
		sar = part in SAR_PARTS
		fc = os.path.join(FW, PARTS[part][0], "file_context-" + part)
		self.default = default_ctx
		self.buckets = {}
		self.count = 0
		with open(fc, "r", errors="surrogateescape") as f:
			for order, line in enumerate(f):
				line = line.strip()
				if not line or line.startswith("#"):
					continue
				line = self.FLAG_RE.sub("", line)
				if " <<none>>" in line:
					continue
				parts = line.split()
				if len(parts) < 2:
					continue
				regex, ctx = parts[0], parts[1]
				if not regex.startswith("/"):
					continue
				# file_context-vendor/-product/-odm are prefixed with the
				# partition name; strip it so paths are partition-relative.
				# SAR system regexes are already rooted at the image root.
				if not sar:
					if regex == "/" + part:
						regex = "/"
					elif regex.startswith("/" + part + "/"):
						regex = regex[len(part) + 1:]
				try:
					cre = re.compile(regex)
				except re.error:
					continue
				lit = literal_prefix(regex)
				self.count += 1
				for a in self._ancestors(lit):
					self.buckets.setdefault(a, []).append((cre, lit, order, ctx))

	@staticmethod
	def _ancestors(lit):
		"""All directory ancestors of a literal prefix, incl. itself."""
		out = ["/"]
		cur = ""
		for comp in [c for c in lit.split("/") if c]:
			cur += "/" + comp
			out.append(cur)
		return out

	def label(self, path):
		best = None
		for a in self._ancestors(path):
			for cre, lit, order, ctx in self.buckets.get(a, ()):
				if not path.startswith(lit):
					continue
				if cre.fullmatch(path):
					key = (len(lit), order)
					if best is None or key > best[0]:
						best = (key, ctx)
		return best[1] if best else self.default


def apply_metadata(part):
	root = os.path.join(WORK, part)
	fs = parse_fs_config(part)
	lab = Labeler(part, PARTS[part][2])
	log("  fs_config entries=%d, file_context rules=%d" % (len(fs), lab.count))
	n_label = n_meta = 0
	for dirpath, dirnames, filenames in os.walk(root, topdown=True):
		rel = "/" + os.path.relpath(dirpath, root).replace("./", "")
		if rel == "/.":
			rel = "/"
		for name in [None] + dirnames + filenames:
			p = rel if name is None else (rel.rstrip("/") + "/" + name)
			full = dirpath if name is None else os.path.join(dirpath, name)
			ctx = lab.label(p)
			try:
				os.setxattr(full, "security.selinux", ctx.encode() + b"\0",
						follow_symlinks=False)
				n_label += 1
			except OSError as e:
				log("  ! xattr %s: %s" % (p, e))
			if p in fs:
				uid, gid, mode = fs[p]
				os.lchown(full, uid, gid)
				if not os.path.islink(full):
					os.chmod(full, mode & 0o7777)
				n_meta += 1
	log("  labeled=%d, fs_config applied=%d" % (n_label, n_meta))
	left = set(fs)
	for dirpath, dirnames, filenames in os.walk(root):
		rel = os.path.relpath(dirpath, root)
		rel = "/" if rel == "." else "/" + rel
		left.discard(rel)
		for n in dirnames + filenames:
			left.discard(rel.rstrip("/") + "/" + n)
	if left:
		log("  note: %d fs_config paths absent from tree (e.g. %s)"
				% (len(left), sorted(left)[0]))


# ---------------------------------------------------------------- images
def build_image(part):
	root = os.path.join(WORK, part)
	img = os.path.join(OUT, part + ".img")
	if os.path.exists(img):
		os.remove(img)
	# lz4hc is required: uncompressed the four partitions cannot fit in the
	# stock group_basic budget. Kernel has CONFIG_EROFS_FS_ZIP=y.
	cmd = ["mkfs.erofs", "-b", "4096", "-zlz4hc,1",
				"-T", "1700000000", img, root]
	run(cmd, stdout=subprocess.DEVNULL)
	size = os.path.getsize(img)
	log("%s.img = %d B (%.1f MiB)" % (part, size, size / 1048576.0))
	return size


def main():
	ap = argparse.ArgumentParser()
	ap.add_argument("--stage", default="all",
			help="all | comma list of partitions | skip")
	ap.add_argument("--no-metadata", action="store_true")
	args = ap.parse_args()

	if os.geteuid() != 0:
		raise SystemExit("run as root (chown/setxattr)")
	parts = list(PARTS) if args.stage == "all" else [p for p in args.stage.split(",") if p]
	os.makedirs(OUT, exist_ok=True)

	for part in parts:
		log("=== " + part)
		stage(part)
		if part in ("system", "vendor", "product"):
			patch_props(part)
		if part == "vendor":
			patch_vendor_vintf()
			patch_fstab()
			patch_init_loopctl("vendor")
		if part == "system":
			patch_matrix()
			# M1_VOLD_DIAG: the M1_LOOPCTL `exec u:r:init:s0 -- ...` lines were
			# rejected by this init ("deprecated syntax for specifying
			# property") and have been removed from init.rc. Do NOT re-insert
			# them; keep `start ueventd` + `exec_start apexd-bootstrap` as-is.
			log("  init.rc: loopctl patch disabled (M1_LOOPCTL exec removed)")
		if not args.no_metadata:
			apply_metadata(part)
		build_image(part)
	log("done")


if __name__ == "__main__":
	main()
