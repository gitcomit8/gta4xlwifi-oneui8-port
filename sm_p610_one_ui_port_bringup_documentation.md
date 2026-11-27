# Samsung Galaxy Tab S6 Lite (SM-P610 / `gta4xlwifi`) — One UI Port Bringup & Reproducible Baseline Guide

## 1. Executive Summary & System Architecture

This document records the complete bringup history, root-cause diagnostics, partition geometry, build scripts, and exact patches required to boot a cross-device Samsung One UI port (Android 16 userspace from `SM-P620_OXM` paired with `SM-P610_OJM` hardware vendor/odm blobs and a custom Linux `4.14.356-openela-rc1` kernel) into the One UI Setup Wizard on the Samsung Galaxy Tab S6 Lite Wi-Fi (`SM-P610`, Exynos 9611 / `gta4xlwifi`).

### Partition & Firmware Topology

| Partition | Source Firmware | Filesystem / Format | Role in Port |
| :--- | :--- | :--- | :--- |
| **`boot`** | Custom `4.14.356-openela-rc1` + stock DTB | Android Boot Image v2 + `cpio` ramdisk | Kernel, early `first_stage_init`, `loop` driver, and ramdisk `fstab.exynos9611` |
| **`vbmeta` / `vbmeta_samsung`** | Disabled AVB verification (`vbmeta_fix.tar`) | AVB 2.0 descriptor | Allows modified `boot` and dynamic `super` partitions to boot |
| **`system`** (incl. `system_ext`) | `SM-P620_OXM` (One UI / Android 16) | EROFS (`-b 4096 -zlz4hc,1`) | Core framework (`services.jar`), `init`, `secilc`, `linkerconfig`, `vold`, `apexd` |
| **`product`** | `SM-P620_OXM` (One UI / Android 16) | EROFS (`-b 4096 -zlz4hc,1`) | Product overlays, `product_sepolicy.cil`, `build.prop` |
| **`vendor`** | `SM-P610_OJM` (Android 13 / Exynos 9611) | EROFS (`-b 4096 -zlz4hc,1`) | Exynos 9611 HALs (`mali` EGL, audio, keymaster, sensors, `fstab.exynos9611`) |
| **`odm`** | `SM-P610_OJM` (Android 13 / Exynos 9611) | EROFS (`-b 4096 -zlz4hc,1`) | ODM hardware configs and `build.prop` |
| **`userdata` (`/data`)** | Formatted in LineageOS Recovery | F2FS (`-O extra_attr`) | Writable user data; must avoid newer F2FS flags unsupported by kernel `4.14` |
| **`metadata`** | Stock partition (`ext4`, `sync`) | ext4 | First-stage dynamic partition metadata & APEX session state |
| **`persistent`** | Hardware FRP partition | Raw block (`by-name/persistent`) | Stores Factory Reset Protection (FRP) state independently of `/data` |

### Dynamic Partition (`super.img`) Geometry

All four logical partitions (`system`, `vendor`, `product`, `odm`) are packed into an Android sparse v1.0 `super.img` using `lpmake`:

* **Device Size (`--device super`):** `6585057280` bytes
* **Group Budget (`--group group_basic`):** `6580862976` bytes (~6.13 GiB)
* **Metadata Size / Slots:** `--metadata-size 65536 --metadata-slots 2`
* **Alignment:** Every partition image size is rounded up to a `4096`-byte boundary before passing to `lpmake`.

---

## 2. Chronological Bringup & Root-Cause Resolution Log

Every boot blocker encountered during bringup progressed sequentially through Android's boot stages (`first_stage_init` $\rightarrow$ `secilc` $\rightarrow$ `apexd-bootstrap` $\rightarrow$ `linkerconfig` $\rightarrow$ `vold` / `userdata` $\rightarrow$ `surfaceflinger` / `zygote64` $\rightarrow$ `system_server` / `AudioService` $\rightarrow$ `KnoxGuardSeService`).

### Stage 1: Kernel & `first_stage_init` EROFS Mount Panic (`~3.03s`)
* **Symptom:** Immediate kernel panic (`InitFatalReboot: signal 6`) at `3.036s` during `first_stage_mount`.
* **Root Cause:**
  1. Legacy `fstab.exynos9611` entries (both inside `boot.img`'s ramdisk and `/vendor/etc/fstab.exynos9611`) passed `barrier=1` and `errors=panic` on `erofs` lines, which Linux `4.14.356`'s `erofs_parse_options` rejects with `EINVAL`.
  2. Passing `--xattr-prefix` to `mkfs.erofs` emitted EROFS incompat feature bits unsupported by `4.14.356` (which only permits `lz4_0padding`).
* **Fix:**
  * Stripped `barrier=1` and `errors=panic` from all `erofs` lines in both the `boot.img` ramdisk `fstab.exynos9611` and `work/vendor/etc/fstab.exynos9611`, leaving strictly `ro`.
  * Built all EROFS images with `mkfs.erofs -b 4096 -zlz4hc,1 -T 1700000000` (never passing `--xattr-prefix`).

### Stage 2: Split SELinux Policy Compilation Abort (`secilc` Exit `254` / `255` at `~3.93s`)
* **Symptom:** `init` logged `/system/etc/selinux/plat_sepolicy_and_mapping.sha256 and /odm/etc/selinux/precompiled_sepolicy.plat_sepolicy_and_mapping.sha256 differ`, invoked `/system/bin/secilc`, and aborted with `Failed to resolve expandtypeattribute statement at /system_ext/etc/selinux/mapping/33.0.cil:334` (`status 254`), followed by `typeattributeset` failures (`line 600`) and `Problems processing genfscon rules`.
* **Root Cause:**
  1. `SM-P610` `vendor`/`odm` targets compatibility mapping `33.0.cil`, while `SM-P620` `system`/`system_ext`/`product` removed several vendor/platform typeattributes (such as `attiqi_app_33_0`).
  2. Both `plat_sepolicy.cil` and `vendor_sepolicy.cil` / `plat_pub_versioned.cil` declared `(genfscon <fs_type> <path> ...)` rules for the same `(fs_type, path)` keys with conflicting contexts.
* **Fix:**
  * Pruned all `(expandtypeattribute ...)` and `(typeattributeset ...)` statements in `*/mapping/33.0.cil` referencing undeclared types/attributes.
  * Deduplicated `(genfscon <fs_type> <path> ...)` entries by `(fs_type, path)` key across the 8 combined CIL policy files (keeping the first `plat_sepolicy.cil` definition and commenting out duplicates).
  * Validated locally via `secilc -m -M true -G -N -c 30 ... -o /tmp/test_sepolicy -f /dev/null`.

### Stage 3: `apexd-bootstrap` Timeout on `/dev/loop-control` (`~5.1s` $\rightarrow$ `35.2s`)
* **Symptom:** Device rebooted at `35.2s` with `bootloader,bootstrap-apexd-failed` after `apexd-bootstrap: Failed to pre-allocate loop devices: wait for '/dev/loop-control' timed out and took 20002ms: No such file or directory`.
* **Root Cause:** Kernel `4.14.356` loaded the loop driver at `0.986s`, and `build_m1_bundle.py` created an empty `/vendor/etc/ueventd.rc`, but SELinux policy restrictions prevented `ueventd` and early-boot daemons from creating/accessing `/dev/loop-control` in `/dev` (`tmpfs`) before `apexd-bootstrap` ran.
* **Fix:**
  * Added `(typepermissive <domain>)` rules in `vendor/etc/selinux/vendor_sepolicy.cil` for early-boot domains (`ueventd`, `apexd`, `vold`, `init`, `vendor_init`, `servicemanager`, `hwservicemanager`, `vndservicemanager`, `zygote`, `surfaceflinger`, `audioserver`, `keystore`, and core HALs).
  * `/dev/loop-control` subsequently initialized within ~420 ms, allowing all 4 bootstrap APEXes (`tzdata`, `virt`, `i18n`, `runtime`) to mount cleanly.

### Stage 4: Dynamic Linker Namespace & VNDK v33 Mismatch (`~7.8s` $\rightarrow$ `76.2s`)
* **Symptom:** `vold` (`8 ms`), `keystore2` (`6 ms`), and `vendor.keymaster-4-0` (`14 ms`) exited with status `1` immediately on launch; after 4 `keystore2` restarts, `init` triggered a critical panic at `~76s`.
* **Root Cause:**
  1. `vendor/build.prop` declared `ro.vndk.version=33`, so `perform_apex_config --bootstrap` (`linkerconfig`) looked for `/apex/com.android.vndk.v33`.
  2. `SM-P620_OXM` only shipped `com.android.vndk.v31.apex` in `system_ext/apex/`. When `linkerconfig` failed to open `v33`, it aborted (`SIGABRT: Check failed: !"undefined var" SANITIZER_DEFAULT_VENDOR is not defined`), leaving `/linkerconfig/ld.config.txt` ungenerated.
  3. Without `/linkerconfig/ld.config.txt`, `vold` and `keystore2` failed with `CANNOT LINK EXECUTABLE: library "libandroidicu.so" not found` (from `com.android.i18n`), and `SM-P610` Android 13 vendor HALs (`composer@2.1`, `sensors@2.0`, `camera.provider@4.0`, `keymaster@4.0`) failed VNDK 33 symbol resolution when tested against `v31`.
* **Fix:**
  * Removed `com.android.vndk.v31.apex` from `work/system/system/system_ext/apex/`.
  * Copied `com.android.vndk.v33.apex` from `UN1CA/prebuilts/samsung/dm1qxxx/system_ext/apex/` into `work/system/system/system_ext/apex/` (`root:root`, `0644`, `u:object_r:system_file:s0`) and kept `ro.vndk.version=33` in `vendor/build.prop`.

### Stage 5: `userdata` (`/data`) F2FS Superblock Incompatibility (`~62.5s`)
* **Symptom:** `mount_all --late` aborted with `Invalid argument` or `Structure needs cleaning` (`EUCLEAN`) on `/dev/block/by-name/userdata` (`sda32`).
* **Root Cause:** Formatting `/data` via LineageOS Recovery's UI either left an ext4 superblock (zeroed at F2FS offset `1024`) or enabled newer F2FS on-disk features rejected by kernel `4.14.356`, while `fstab.exynos9611` originally lacked `formattable`.
* **Fix:**
  * Ensured `patch_fstab_m1.py` includes `formattable` on `/dev/block/by-name/userdata` in `vendor/etc/fstab.exynos9611`.
  * Formatted `userdata` manually in LineageOS Recovery ADB shell using 4.14-compatible flags:
    ```sh
    umount /data 2>/dev/null || true
    mkfs.f2fs -f -O extra_attr /dev/block/by-name/userdata
    ```

### Stage 6: `surfaceflinger`, `zygote64`, and `adbd` Native Crashes (`SIGABRT`)
* **Symptom:** `surfaceflinger` and `zygote64` aborted with `couldn't find an OpenGL ES implementation, make sure one of persist.graphics.egl, ro.hardware.egl and ro.board.platform is set`; `adbd` aborted at `main.cpp:181` with `Could not set SELinux context` (`setcon("u:r:su:s0")`).
* **Root Cause:**
  1. `vendor/build.prop` lacked `ro.hardware.egl=mali` and `ro.board.platform=exynos9611` required by `libEGL` to load `libGLES_mali.so`.
  2. Setting `ro.secure=0`, `ro.adb.secure=0`, or `service.adb.root=1` on a `user/release-keys` policy caused `adbd` to attempt `setcon("u:r:su:s0")`, which fails with `EINVAL` because `u:r:su:s0` does not exist in release SELinux policy.
* **Fix:**
  * Set `ro.hardware.egl=mali` and `ro.board.platform=exynos9611` in `vendor/build.prop`.
  * Set `ro.secure=1`, `ro.debuggable=1`, `service.adb.root=0`, and `persist.sys.usb.config=mtp,adb` in `system/system/build.prop` (stripping `ro.adb.secure=0` and `service.adb.tcp.port=5555`).

### Stage 7: `audioserver` `SIGSEGV` & `system_server` 60-Second Watchdog Loop
* **Symptom:** Device reached the Samsung Galaxy boot animation, then looped every ~69 seconds with `*** WATCHDOG KILLING SYSTEM PROCESS: Blocked in monitor com.android.server.audio.AudioService` (`Audioserver died.`).
* **Root Cause:**
  1. `vendor/etc/audio_effects_sec.xml` declared `<stream type="sec_voice_communication">`, rejected by Android 16's `EffectsConfig`.
  2. One UI's `lib_SoundBooster_ver1130.so` crashed (`SEGV_MAPERR` in `LoadParameter_File -> SoundBooster_Legacy::SetPar`) when parsing SM-P610's legacy `/vendor/etc/SoundBoosterParam.txt`.
* **Fix:**
  * Stripped the `<stream type="sec_voice_communication">...</stream>` XML block from `work/vendor/etc/audio_effects_sec.xml`.
  * Removed `work/vendor/etc/SoundBoosterParam.txt` so `libsamsungSoundbooster_plus_legacy.so` falls back cleanly to built-in defaults.

### Stage 8: Cross-Partition Build Fingerprint Mismatch Popup
* **Symptom:** Non-blocking `"Android System: There's an internal problem with your device. Contact your manufacturer for details."` dialog on boot.
* **Root Cause:** `Build.isBuildConsistent()` detected differing `ro.*.build.fingerprint` values across `system` (`SM-P620`), `vendor`, `product`, and `odm` (`SM-P610`).
* **Fix:** Synced `ro.vendor.build.fingerprint`, `ro.product.build.fingerprint`, and `ro.odm.build.fingerprint` across all staged `build.prop` files to match `ro.system.build.fingerprint`.

### Stage 9: Knox Guard (`3010` & `8135`) Lock Screens
* **Symptom:**
  1. Initial boot displayed Knox Guard lock `(3010)` because `TZ_KGTA` returned `-1006` on Exynos 9611 TEEgris.
  2. Deleting `KnoxGuard.apk` alone caused `KnoxGuardSeService` inside `services.jar` (`IntegritySeUtil.checkKGClientIntegrity()`) to throw `NameNotFoundException: com.samsung.android.kgclient` and trigger lock `(8135)` (`"device services was uninstalled without authorization"`) two steps into Setup Wizard.
* **Fix:**
  1. Removed `work/system/system/priv-app/KnoxGuard`.
  2. Decompiled `work/system/system/framework/services.jar` with `apktool 3.0.3` (handles DEX `041`), patched `KnoxGuardSeService.<init>(Landroid/content/Context;)V` to immediately throw `UnsupportedOperationException("KnoxGuard is unsupported")`, rebuilt with `_JAVA_OPTIONS="-Xmx4g" apktool b`, 4-byte aligned with `zipalign -f -p 4`, and removed stale `services.jar.prof` / `oat` / `.odex` / `.vdex` files.

### Stage 10: Post-Regression Discovery (`work/` Caching & Regressions)
* **Critical Build Pipeline Lesson:** `tools/build_m1_bundle.py` skips staging when `UN1CA/out/m1/work/<part>` already exists. Consequently:
  * Re-running `--stage system` repacked stale manual edits (`m1_usb_diag.rc`, `vold.rc.bak`, `service.adb.tcp.port=5555`, `ro.adb.secure=0`), causing `system_server` (`InstallPackageHelper.scanApexPackages`) to fail on `/data/apex/decompressed/com.android.adbd@360527560.decompressed.apex` (`reboot,recoveryDecompressedApex`).
  * Deleting `work/` completely wiped all unscripted manual patches (Stages 2, 3, 4, 6, 7, 8, and 9), requiring a tracked `baseline_overlay/` + `apply_baseline_overlay.sh` workflow in Git.
* **FRP Persistence Note:** The `"unauthorized attempt to reset the device"` prompt during Setup Wizard comes from `/dev/block/by-name/persistent` (Factory Reset Protection), which is intentionally untouched when formatting `userdata` in LineageOS Recovery.

---

## 3. Exact Build, Overlay & Verification Scripts

### 3.1 `.gitignore` (Excludes Multi-GB Donor Firmware, Nested Repos & Built Images)

```gitignore
# Embedded git repos & large source trees
9-ita/
UN1CA/
kernel/

# Large images, archives, and caches
*.img
*.tar
*.tar.*
*.zip
*.raw
*.bin
__pycache__/
```

### 3.2 `apply_baseline_overlay.sh` (Re-Applies All Working Patches Onto a Fresh `work/` Tree)

```bash
#!/usr/bin/env bash
set -euo pipefail

W="/home/amb/s6lite-oneui-port/UN1CA/out/m1/work"
OV="/home/amb/s6lite-oneui-port/baseline_overlay"

# 1. Remove donor files that must be absent in the working baseline
rm -rf "$W/system/system/priv-app/KnoxGuard" \
	"$W/system/system/framework/services.jar.prof" \
	"$W/system/system/framework/oat" \
	"$W/system/system/framework/services.odex" \
	"$W/system/system/framework/services.vdex" \
	"$W/vendor/etc/SoundBoosterParam.txt"
rm -f "$W/system/system/system_ext/apex"/com.android.vndk.v31.apex

# 2. Copy all tracked patched files into work/
cp -a "$OV"/. "$W"/
echo "Applied baseline_overlay -> $W"
```

### 3.3 Tracked Files Inside `baseline_overlay/`

```text
baseline_overlay/
├── odm/
│   └── etc/
│       └── build.prop
├── product/
│   └── etc/
│       ├── build.prop
│       └── selinux/
│           ├── mapping/
│           │   └── 33.0.cil
│           └── product_sepolicy.cil
├── system/
│   └── system/
│       ├── build.prop
│       ├── etc/
│       │   └── selinux/
│       │       ├── mapping/
│       │       │   └── 33.0.cil
│       │       └── plat_sepolicy.cil
│       ├── framework/
│       │   └── services.jar
│       └── system_ext/
│           ├── apex/
│           │   └── com.android.vndk.v33.apex
│           └── etc/
│               └── selinux/
│                   ├── mapping/
│                   │   └── 33.0.cil
│                   └── system_ext_sepolicy.cil
└── vendor/
    ├── build.prop
    └── etc/
        ├── audio_effects_sec.xml
        └── selinux/
            ├── plat_pub_versioned.cil
            └── vendor_sepolicy.cil
```

---

## 4. Reproducible Clean-Build & Flash Workflow

Whenever you want to rebuild from scratch or recover from a broken experiment:

1. **Revert tracked scripts/overlay in Git and reset `work/`:**
	```bash
	cd /home/amb/s6lite-oneui-port
	git checkout -- .
	rm -rf UN1CA/out/m1/work UN1CA/out/m1/*.img UN1CA/out/m1/*.tar
	```

2. **Stage raw donor trees (`build_m1_bundle.py` creates `work/` and runs automated VINTF/fstab/loopctl patches), apply `baseline_overlay/`, and compile EROFS images with full metadata:**
	```bash
	# Initial staging + automated script patches
	python3 /home/amb/s6lite-oneui-port/tools/build_m1_bundle.py --stage all

	# Overlay all manual patches (KnoxGuard services.jar, VNDK v33, CIL prunes, typepermissive, props, audio)
	/home/amb/s6lite-oneui-port/apply_baseline_overlay.sh

	# Re-run metadata & mkfs.erofs across all 4 partitions (preserves every overlay file + stamps xattrs)
	python3 /home/amb/s6lite-oneui-port/tools/build_m1_bundle.py --stage all
	```

3. **Pack and verify `super.img` into a named Odin `.tar`:**
	```bash
	/home/amb/s6lite-oneui-port/pack_m1_super.sh m1_clean_baseline.tar --skip-bundle
	```
	*Confirm `pack_m1_super.sh` prints `Verified system: MATCH`, `Verified vendor: MATCH`, `Verified product: MATCH`, and `Verified odm: MATCH`.*

4. **Prepare `/data` in LineageOS Recovery (only needed when switching from another ROM or clearing `/data`) and flash in Odin3:**
	```sh
	# In LineageOS Recovery -> Advanced -> Enable ADB:
	umount /data 2>/dev/null || true
	mkfs.f2fs -f -O extra_attr /dev/block/by-name/userdata
	```
	* Boot to **Download Mode** (`Vol Up + Vol Down + USB`), load `m1_clean_baseline.tar` into **Odin3 $\rightarrow$ `AP`** (keep **NAND Erase All** unchecked), and click **Start**.
	* Wait ~3–4 minutes on first boot for ART `dex2oat` compilation to reach the One UI Setup Wizard.

---

## 5. Known Remaining Polish Items (Post-Baseline)

Once the current baseline passes overnight stability testing, tackle these isolated items one commit at a time on a Git branch:

1. **PC USB Gadget / MTP & ADB Enumeration (`init.exynos9611.usb.rc`):**
	* Kernel `4.14.356` uses pure `configfs` (no `/sys/class/android_usb/android0/functions` node), while stock `init.exynos9611.usb.rc` sets `sys.usb.configfs=2` and pre-links 13 `ffs.*` endpoints into `configs/b.1/`.
	* Needs a clean pure-`configfs` `init.exynos9611.usb.rc` (`sys.usb.configfs=1`, `idVendor=0x04e8`, `idProduct=0x6860`, `sys.usb.controller=13200000.dwc3`) with handlers for Samsung's `mtp,acm` and `mtp,acm,adb` mode strings.
2. **Battery Capacity UI (`7040 mAh`):**
	* Hardware fuel gauge (`sm5713`) already reports `7040000 uAh` (`7040 mAh`), while `SM-P620`'s `framework-res.apk` (`res/xml/power_profile.xml`) defaults `battery.capacity` to `1000`. Update `<item name="battery.capacity">7040</item>` in `framework-res.apk` and stage into `baseline_overlay/`.
3. **Developer Options Crash (`SecSettings.apk`) & SSRM Policy Warning:**
	* Capture the Java stack trace via `logcat -b crash` once USB ADB is active and patch the missing `SemFloatingFeature` / fragment reference in `SecSettings.apk`.
4. **Background Daemon Cleanup & SELinux Enforcing Audit:**
	* Disable noisy `bootchecker` and `HeatmapThread` (`/efs/FactoryApp/bsoh` `EACCES` loop) services, audit `avc: denied` logs across all subsystems, and transition `androidboot.selinux=enforcing`.