#!/usr/bin/env python3
"""Static pre-flight data extraction for the SM-P610 One UI port.

Reads only (/tmp extractions):
	/tmp/p620sys/system|system_ext|product  P620 donor framework (A16, SDK 36)
	/tmp/p620vendor                        P620 donor vendor (reference only)
	/tmp/p610vendor                        P610 target vendor (A13, ext4)
	/tmp/p610odm                           P610 target odm
	/tmp/p610vintf                         P610 stock A13 system /etc/vintf (known-good pair)

Writes:
	docs/preflight-data.md   machine-derived tables (this script's output)
	docs/elf-dlkm-audit.md   lib shadowing + module references

The interpretation lives in docs/hal-gap.md, written by hand from this data.
Nothing here modifies the extracted trees.
"""

import os
import re
import sys
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P620 = "/tmp/p620sys"
P620_VENDOR = "/tmp/p620vendor"
P610_VENDOR = "/tmp/p610vendor"
P610_ODM = "/tmp/p610odm"
P610_STOCK_VINTF = "/tmp/p610vintf"
DEFCONFIG = os.path.join(REPO, "kernel/lineageOS_kernel/arch/arm64/configs/exynos9611-gta4xlwifi_defconfig")

LEVEL_NAME = {
	"3": "9 Pie", "4": "10 Q", "5": "11 R", "6": "12 S", "7": "13 T", "8": "14 U",
	"202404": "15 V", "202504": "16 B",
}


# ---------------------------------------------------------------- XML parsing

def strip_ns(tree):
	for el in tree.iter():
		if "}" in el.tag:
			el.tag = el.tag.split("}", 1)[1]
	return tree


def hal_entry(hal):
	return {
		"fmt": hal.get("format", "hidl"),
		"name": (hal.findtext("name") or "").strip(),
		"versions": [(v.text or "").strip() for v in hal.findall("version")],
		"fqnames": [(f.text or "").strip() for f in hal.findall("fqname")],
		"interfaces": [{
			"name": (i.findtext("name") or "").strip(),
			"instances": [(x.text or "").strip() for x in i.findall("instance")],
		} for i in hal.findall("interface")],
		"optional": hal.get("optional") == "true",
	}


def parse_matrix(path):
	try:
		root = strip_ns(ET.parse(path)).getroot()
	except ET.ParseError as exc:
		print("WARN cannot parse %s: %s" % (path, exc), file=sys.stderr)
		return None, [], []
	hals = [hal_entry(h) for h in root.findall("hal")]
	kernel = []
	for kern in root.findall("kernel"):
		cfgs = []
		for c in kern.findall("config"):
			val_el = c.find("value")
			cfgs.append((
				(c.findtext("key") or "").strip(),
				(val_el.text or "").strip() if val_el is not None else "",
			))
		conds = [(c.findtext("key") or "").strip() for c in kern.findall("conditions/config")]
		kernel.append({"version": kern.get("version", "?"), "configs": cfgs, "conditions": conds})
	return (root.get("level", "?"), root.get("type", "?")), hals, kernel


def parse_manifest(path):
	try:
		root = strip_ns(ET.parse(path)).getroot()
	except ET.ParseError as exc:
		print("WARN cannot parse %s: %s" % (path, exc), file=sys.stderr)
		return []
	return [hal_entry(h) for h in root.iter("hal") if hal_entry(h)["name"]]


def manifest_paths(root):
	out = []
	vintf = os.path.join(root, "etc/vintf")
	if not os.path.isdir(vintf):
		return out
	if os.path.isfile(os.path.join(vintf, "manifest.xml")):
		out.append(os.path.join(vintf, "manifest.xml"))
	mdir = os.path.join(vintf, "manifest")
	if os.path.isdir(mdir):
		out.extend(os.path.join(mdir, f) for f in sorted(os.listdir(mdir)) if f.endswith(".xml"))
	return out


def collect_manifests(root):
	paths = manifest_paths(root)
	entries = []
	for p in paths:
		entries.extend(parse_manifest(p))
	return entries, paths


def collect_matrices(vintf_dir):
	found = []
	if not os.path.isdir(vintf_dir):
		return found
	for f in sorted(os.listdir(vintf_dir)):
		if f.startswith("compatibility_matrix") and f.endswith(".xml"):
			p = os.path.join(vintf_dir, f)
			(level, kind), hals, kern = parse_matrix(p)
			found.append({"path": p, "level": level, "kind": kind, "hals": hals, "kernel": kern})
	return found


# ---------------------------------------------------------------- version logic

def parse_range(spec):
	"""HIDL '1.0' -> (1,0,0); '1.0-2' -> (1,0,2)."""
	if "-" in spec:
		lo, hi = spec.split("-", 1)
		p = lo.split(".")
		return (int(p[0]), int(p[1]) if len(p) > 1 else 0, int(hi))
	p = spec.split(".")
	return (int(p[0]), int(p[1]) if len(p) > 1 else 0, int(p[1]) if len(p) > 1 else 0)


def fq_parts(fq, default_major=1):
	m = re.match(r"@(\d+)(?:\.(\d+))?::(.+)$", fq)
	if m:
		return int(m.group(1)), int(m.group(2) or 0), m.group(3)
	return default_major, 0, fq


def spec_matches(provided, spec, fmt):
	if fmt == "aidl":
		parts = spec.split("-")
		try:
			lo = int(parts[0])
			hi = int(parts[1]) if len(parts) > 1 else lo
		except ValueError:
			return False
		return lo <= provided[0] <= hi
	try:
		major, lo, hi = parse_range(spec)
	except ValueError:
		return False
	return provided[0] == major and lo <= provided[1] <= hi


def is_hard(req):
	"""Hard FCM requirement: not optional, and has at least one concrete instance."""
	if req.get("optional"):
		return False
	if not req["interfaces"]:
		return True
	return any(inst and inst != ".*" for i in req["interfaces"] for inst in i["instances"])


def provided_versions(entries, name):
	out = set()
	for e in entries:
		if e["name"] != name:
			continue
		vers = list(e["versions"]) or (["1"] if e["fmt"] == "aidl" else [])
		for v in vers:
			try:
				r = parse_range(v)
			except ValueError:
				continue
			out.add((e["fmt"], r[0], r[1]))
		for fq in e["fqnames"]:
			major, minor, _ = fq_parts(fq)
			out.add((e["fmt"], major, minor))
	return out


def check_requirement(req, provided):
	name = req["name"]
	prov = provided_versions(provided, name)
	if not prov:
		return False, "no provider"
	if req["fqnames"]:
		default_major = 1
		if req["versions"]:
			try:
				default_major = parse_range(req["versions"][0])[0]
			except ValueError:
				pass
		for fq in req["fqnames"]:
			major, minor, rest = fq_parts(fq, default_major)
			iface, _, inst = rest.partition("/")
			hit = False
			for e in provided:
				if e["name"] != name:
					continue
				for pfq in e["fqnames"]:
					p_major, p_minor, prest = fq_parts(pfq, default_major)
					p_iface, _, p_inst = prest.partition("/")
					if p_major == major and p_minor >= minor and p_iface == iface and (not inst or p_inst == inst):
						hit = True
			if not hit:
				return False, "missing " + fq
		return True, "ok"
	if not req["versions"]:
		return True, "ok"
	for spec in req["versions"]:
		if any(spec_matches((p[1], p[2]), spec, req["fmt"]) for p in prov):
			return True, "ok"
	have = ", ".join("%d.%d" % (p[1], p[2]) for p in sorted(prov))
	return False, "none of %s (have %s)" % (",".join(req["versions"]), have)


# ---------------------------------------------------------------- kernel

def parse_defconfig(path):
	cfg = {}
	if not os.path.isfile(path):
		return cfg
	for line in open(path, errors="replace"):
		line = line.strip()
		m = re.match(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$", line)
		if m:
			cfg[m.group(1)] = m.group(2).strip('"')
		m = re.match(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$", line)
		if m:
			cfg[m.group(1)] = "n"
	return cfg


def unmet_configs(block, cfg):
	for key in block["conditions"]:
		if key == "CONFIG_ARM" and cfg.get("CONFIG_ARM64") == "y":
			return None
		if key == "CONFIG_X86" or key == "CONFIG_X86_64":
			return None
		if key == "CONFIG_ACPI" and cfg.get("CONFIG_ACPI") != "y":
			return None
	bad = []
	for key, want in block["configs"]:
		have = cfg.get(key, "n")
		if have == want or (have in ("y", "m") and want in ("y", "m")):
			continue
		bad.append((key, want, have))
	return bad


# ---------------------------------------------------------------- report

def load_all():
	donor = []
	for part in ("system", "system_ext", "product"):
		donor.extend(collect_matrices(os.path.join(P620, part, "etc/vintf")))
	p610, p610_paths = collect_manifests(P610_VENDOR)
	p610 = p610 + collect_manifests(P610_ODM)[0]
	p620, p620_paths = collect_manifests(P620_VENDOR)
	stock = collect_matrices(os.path.join(P610_STOCK_VINTF, "vintf"))
	return donor, p610, p620, stock, p610_paths, p620_paths


def data_report():
	donor, p610, p620, stock, p610_paths, p620_paths = load_all()
	add = []
	w = add.append

	w("# Pre-flight data (machine output)")
	w("")
	w("Generated by `tools/preflight_audit.py`. Interpretation: `docs/hal-gap.md`.")
	w("")

	w("## Sources")
	w("")
	for m in sorted(donor, key=lambda x: str(x["level"])):
		w("- P620 matrix `%s` level=%s type=%s hal_entries=%d" % (
			os.path.basename(m["path"]), m["level"], m["kind"], len(m["hals"])))
	for m in sorted(stock, key=lambda x: str(x["level"])):
		w("- P610 stock matrix `%s` level=%s hal_entries=%d" % (
			os.path.basename(m["path"]), m["level"], len(m["hals"])))
	w("- P610 vendor manifests: %d files, %d HAL entries" % (len(p610_paths), len(p610)))
	w("- P620 vendor manifests: %d files, %d HAL entries" % (len(p620_paths), len(p620)))
	w("")

	def stats(matrices, provided):
		out = {}
		for m in matrices:
			hard = bad = 0
			for req in m["hals"]:
				if not is_hard(req):
					continue
				hard += 1
				if not check_requirement(req, provided)[0]:
					bad += 1
			cur = out.setdefault(m["level"], [0, 0])
			cur[0] += hard
			cur[1] += bad
		return out

	w("## Matrix check counts")
	w("")
	w("A mismatch here is **not** proof of a boot failure: many FCM entries are satisfied by APEX or")
	w("framework services rather than the vendor manifest. The donor's own pairing is the control.")
	w("")
	w("| matrices | checked against | level | hard reqs | mismatches |")
	w("|---|---|---|---|---|")
	for lvl, (hard, bad) in sorted(stats(stock, p610).items(), key=lambda kv: (len(kv[0]), kv[0])):
		w("| P610 stock A13 | P610 vendor (known good) | %s | %d | %d |" % (lvl, hard, bad))
	for lvl, (hard, bad) in sorted(stats(donor, p620).items(), key=lambda kv: (len(kv[0]), kv[0])):
		w("| P620 A16 donor | P620 vendor (control) | %s | %d | %d |" % (lvl, hard, bad))
	for lvl, (hard, bad) in sorted(stats(donor, p610).items(), key=lambda kv: (len(kv[0]), kv[0])):
		w("| P620 A16 donor | P610 vendor (port) | %s | %d | %d |" % (lvl, hard, bad))
	w("")

	def as_map(entries):
		out = {}
		for e in entries:
			for f, major, minor in provided_versions([e], e["name"]):
				out.setdefault(e["name"], set()).add("%s %d.%d" % (f, major, minor))
		return out

	a, b = as_map(p610), as_map(p620)
	w("## HAL delta: P610 vendor vs P620 vendor")
	w("")
	w("- HAL names: P610 %d, P620 %d" % (len(a), len(b)))
	w("")
	w("### Provided by P620 vendor, absent from P610 vendor (%d)" % len(set(b) - set(a)))
	w("")
	for n in sorted(set(b) - set(a)):
		w("- `%s` -> %s" % (n, ", ".join(sorted(b[n]))))
	w("")
	w("### Provided by P610 vendor, absent from P620 vendor (%d)" % len(set(a) - set(b)))
	w("")
	for n in sorted(set(a) - set(b)):
		w("- `%s` -> %s" % (n, ", ".join(sorted(a[n]))))
	w("")

	watch = [
		"vendor.samsung.hardware.sysinput",
		"vendor.samsung.hardware.audio",
		"android.hardware.audio",
		"android.hardware.audio.effect",
		"vendor.samsung.hardware.security.hdcp.wifidisplay",
		"android.hardware.camera.provider",
		"vendor.samsung.hardware.camera.provider",
		"android.hardware.graphics.composer",
		"android.hardware.graphics.allocator",
		"android.hardware.health",
		"android.hardware.sensors",
		"android.hardware.security.keymint",
		"vendor.samsung.hardware.keymint",
		"android.hardware.keymaster",
		"android.hardware.gatekeeper",
		"android.hardware.wifi",
		"vendor.samsung.hardware.wifi",
		"vendor.samsung.hardware.bluetooth.a2dp",
	]
	w("## Version audit of gate-relevant interfaces")
	w("")
	w("| HAL | P610 vendor | P620 vendor | A16 framework client libs |")
	w("|---|---|---|---|")
	sys_lib_names = set()
	for part in ("system", "system_ext", "product"):
		for sub in ("lib", "lib64"):
			d = os.path.join(P620, part, sub)
			if os.path.isdir(d):
				sys_lib_names.update(os.listdir(d))
	for n in watch:
		# Client libs are named '<hal>@x.y.so', '<hal>-V<n>-ndk.so' or '<hal>-ndk.so'.
		rx = re.compile(r"^" + re.escape(n) + r"(@|-V\d+|-ndk|-V)\S*$")
		clients = sorted(x for x in sys_lib_names if rx.match(x))
		w("| `%s` | %s | %s | %s |" % (
			n,
			", ".join(sorted(a.get(n, []))) or "-",
			", ".join(sorted(b.get(n, []))) or "-",
			", ".join("`%s`" % c for c in clients[:3]) or "**none**",
		))
	w("")

	cfg = parse_defconfig(DEFCONFIG)
	w("## Kernel config: unmet entries from the donor matrices")
	w("")
	w("Evaluated against `exynos9611-gta4xlwifi_defconfig` (%d CONFIG keys)." % len(cfg))
	w("")
	seen = set()
	per_level = {}
	for m in donor:
		for block in m["kernel"]:
			key = (block["version"], tuple(block["configs"]), tuple(block["conditions"]))
			if key in seen:
				continue
			seen.add(key)
			bad = unmet_configs(block, cfg)
			if bad is None:
				continue
			cur = per_level.setdefault(m["level"], set())
			cur.update(bad)
	if not per_level:
		w("None.")
	else:
		w("| level | unique unmet CONFIG keys |")
		w("|---|---|")
		for lvl in sorted(per_level, key=lambda x: (len(x), x)):
			w("| %s | %s |" % (lvl, ", ".join("%s(have %s)" % (k, h) for k, _, h in sorted(per_level[lvl]))))
	w("")
	w("Note: most entries are hardening/build knobs for GKI 5.10+ builds (CFI, KFENCE, STACKPROTECTOR,")
	w("AS_IS_LLVM, LD_IS_LLD). They describe how the kernel is built, not interfaces the framework needs.")
	w("")
	return add


SOC_PATTERNS = (
	"8825", "erd", "s5e", "exynos", "libscsc", "npu_", "_npu", "ispp", "libisp",
	"libmfc", "mali", "gpudata", "sbwc", "decon", "libhdcp", "tencor", "abox", "cpif",
)


def elf_report():
	add = []
	w = add.append
	w("# ELF / DLKM audit: P620 (Exynos 1280) framework vs P610 (Exynos 9611) vendor")
	w("")
	w("Generated by `tools/preflight_audit.py`. Compared by basename, which is what the linker resolves.")
	w("")

	fw = {}
	for part in ("system", "system_ext", "product"):
		for sub in ("lib", "lib64"):
			d = os.path.join(P620, part, sub)
			if not os.path.isdir(d):
				continue
			for f in os.listdir(d):
				fw.setdefault(f, []).append(os.path.join(d, f))

	vd = {}
	for sub in ("lib", "lib64", "odm/lib", "odm/lib64", "vendor_dlkm/lib", "vendor_dlkm/lib64"):
		d = os.path.join(P610_VENDOR, sub)
		if not os.path.isdir(d):
			continue
		for f in os.listdir(d):
			vd.setdefault(f, []).append(os.path.join(d, f))

	shared = sorted(set(fw) & set(vd))
	w("- P620 framework libs: %d" % len(fw))
	w("- P610 vendor libs: %d" % len(vd))
	w("- Same basename in both: %d" % len(shared))
	w("")

	w("## SoC-graphics-Samsung names present in both")
	w("")
	interesting = [s for s in shared if any(p in s.lower() for p in SOC_PATTERNS)]
	if interesting:
		w("| lib | P620 (system) | P610 (vendor) |")
		w("|---|---|---|")
		for s in interesting:
			w("| `%s` | %s | %s |" % (s, fw[s][0].replace(P620, "P620"), vd[s][0].replace(P610_VENDOR, "P610v")))
	else:
		w("None.")
	w("")

	w("## Exynos 1280 libs inside the P620 framework")
	w("")
	soc = sorted(n for n in fw if any(p in n.lower() for p in SOC_PATTERNS))
	for n in soc:
		w("- `%s`" % n)
	if not soc:
		w("None by name.")
	w("")

	w("## Module and dlkm references in the donor framework init scripts")
	w("")
	hits = []
	for part in ("system", "system_ext", "product"):
		d = os.path.join(P620, part, "etc/init")
		if not os.path.isdir(d):
			continue
		for f in sorted(os.listdir(d)):
			if not f.endswith(".rc"):
				continue
			p = os.path.join(d, f)
			try:
				for ln, line in enumerate(open(p, errors="replace"), 1):
					if any(t in line for t in ("vendor_dlkm", "system_dlkm", "lib/modules", "insmod")):
						hits.append((p.replace(P620, "P620"), ln, line.strip()[:160]))
			except OSError:
				pass
	if hits:
		w("| file | line | content |")
		w("|---|---|---|")
		for p, ln, txt in hits:
			w("| %s | %d | `%s` |" % (p, ln, txt))
	else:
		w("No `vendor_dlkm` / `system_dlkm` / `insmod` reference in the donor framework init scripts.")
	w("")
	return add


def main():
	os.makedirs(os.path.join(REPO, "docs"), exist_ok=True)
	data = data_report()
	open(os.path.join(REPO, "docs/preflight-data.md"), "w").write("\n".join(data) + "\n")
	elf = elf_report()
	open(os.path.join(REPO, "docs/elf-dlkm-audit.md"), "w").write("\n".join(elf) + "\n")
	print("wrote docs/preflight-data.md (%d lines)" % len(data))
	print("wrote docs/elf-dlkm-audit.md (%d lines)" % len(elf))


if __name__ == "__main__":
	main()
