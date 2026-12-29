---
name: yocto-linux
description: Build embedded Linux images with Yocto and OpenEmbedded: bitbake failures, layers, recipes, bbappends, devtool, kernel config and image contents for Arm boards such as STM32MP1 and MP2. Use when the project has bblayers.conf, recipes or bitbake errors.
---

# Yocto

**Find the release first**: `LAYERSERIES_CORENAMES` in `meta/conf/layer.conf`. Every layer must support the same one (`LAYERSERIES_COMPAT`). As of December 2026, Wrynose (6.0) and Scarthgap (5.0) are the LTS releases. Syntax changed over the years, so copy patterns from recipes in *this* tree.

## A build failed

```
python3 ${CLAUDE_SKILL_DIR}/scripts/failed_task.py <build folder>
```
It finds the last failed build and prints the first real error of each failed task. Then act by task:

| Task | Usually |
|---|---|
| do_fetch | Network, proxy, moved upstream, wrong SRCREV or branch, checksum |
| do_patch | The patch doesn't apply to this version: refresh it with devtool |
| do_configure | A missing `DEPENDS` or a wrong option in `EXTRA_OECMAKE` / `EXTRA_OECONF` / `PACKAGECONFIG` |
| do_compile | A missing `DEPENDS`, or a Makefile that ignores `CC` and `LDFLAGS` |
| do_install, do_package | Files not covered by `FILES:${PN}` |
| do_package_qa | Read the QA name in brackets and fix the cause. Don't add `INSANE_SKIP` to silence it |
| do_rootfs | A package that doesn't exist or conflicts |

Don't "fix" with `cleansstate` on everything or by deleting `tmp`: it costs hours and hides the cause.

## Look before you edit

- `bitbake-getvar -r <recipe> <VAR>`: the final value, and which file set it. This answers most "why" questions.
- `bitbake-layers show-appends`, `show-recipes <name>`, `show-overlayed`
- `oe-pkgdata-util find-path <file on target>`: which package a file came from

## Change things in your own layer

- Never edit poky, oe-core or a vendor layer. Make a `.bbappend` in your layer. `bitbake-layers create-layer` makes one.
- `devtool modify <recipe>`, edit, `devtool build`, `devtool deploy-target <recipe> root@<board>`, then `devtool finish <recipe> <layer>` turns your commits into patches.
- Override syntax uses colons: `SRC_URI:append`, `FILES:${PN}`, `RDEPENDS:${PN}`. Underscores are the old form and are silently ignored in places.
- `:append` needs its own leading space: `IMAGE_INSTALL:append = " mypkg"`.
- `DEPENDS` is for building, `RDEPENDS:${PN}` for running on the board.
- On recent releases, source is unpacked to `UNPACKDIR`. The old `S = "${WORKDIR}/git"` is now a hard error there: remove the line.
- Kernel: `devtool modify virtual/kernel`, or a config fragment (`.cfg`) in a bbappend. Check that it took effect in the built `.config`: whether fragments apply depends on the kernel recipe.

## Costs

The first build of an image takes hours and over 100 GB of disk. Say so before starting one. Build the single recipe first: `bitbake <recipe>`. Keep `DL_DIR` and `SSTATE_DIR` outside the build folder.

Writing the image to a card or eMMC overwrites the whole device. Confirm the device name with the user every time. Then see linux-bringup.
