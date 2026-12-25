#!/usr/bin/env python3
"""disp_op13_fix.py <display-drivers>：适配 OnePlus 13 自带显示驱动（SM8750 版本，高通显示 techpack
含一加显示扩展 oplus/SM8750），使其在 6.18 上编入 msm_drm 并包含该扩展。scripts/build_display.sh 在
build_vendor.sh 已修复的 OnePlus 13 源码副本上运行本脚本（通用 6.6 -> 6.18 扫描替换已事先完成）。

1. 适配 6.7 .. 6.13 内核 API 变更，移植自 OnePlus 15 同款驱动（6.12 源码树）中高通的处理方式：
   已移除的 DRM 字段（output_poll_changed、lastclose——改为在最后一个 fd 的 postclose 时调用——及 date）、
   file_operations 的 FOP_UNSIGNED_OFFSET（6.12 起缺少它会导致 drm_open() 拒绝打开设备）、iommu_present()
   （6.13 移除，改为检测 platform 设备是否挂在 IOMMU 之后）、DP MST payload 辅助函数 6.10 参数变更、
   of_property_for_each_u32() 6.11 参数变更、vmap() 头文件，以及通用替换已改定义但未改原型的 void platform remove()。
2. 按一加构建方式将扩展编入模块（display_modules.bzl 中由 targets/sun.bzl 开启选项对应的源文件，
   及其头文件目录 BUILD.bazel 的 oplus_drm_headers）。高通原版 Kbuild 不含此扩展；
   config/gki_sundispconf.h 已定义除 OPLUS_FEATURE_APDMR 外的全部选项。

具备幂等性；任何锚点缺失均报错退出（说明目标源码树已变动）。"""

import os
import re
import sys

IOMMU_DEF = """
/* op13: iommu_present() is gone (6.13): whether a platform device sits behind an IOMMU, as the
 * OnePlus 15's release of this driver asks it (scripts/disp_op13_fix.py) */
static int k618_iommu_mapped(struct device *dev, void *data)
{
	if (device_iommu_mapped(dev)) {
		*(bool *)data = true;
		return 1;
	}
	return 0;
}

bool k618_iommu_present(void)
{
	static int known;	/* 0: not asked yet, 1: present, -1: not */
	bool present = false;

	if (!known) {
		bus_for_each_dev(&platform_bus_type, NULL, &present, k618_iommu_mapped);
		known = present ? 1 : -1;
	}
	return known > 0;
}
"""

EDITS = [
    # iommu_present()
    ("msm/msm_drv.h", "#endif /* __MSM_DRV_H__ */",
     "bool k618_iommu_present(void);\t/* op13 (scripts/disp_op13_fix.py) */\n\n#endif /* __MSM_DRV_H__ */"),
    ("msm/msm_drv.c", "static void msm_postclose(struct drm_device *dev, struct drm_file *file)\n{",
     IOMMU_DEF.lstrip("\n") + "\nstatic void msm_lastclose(struct drm_device *dev);\n\n"
     "static void msm_postclose(struct drm_device *dev, struct drm_file *file)\n{"),
    # lastclose：6.12 从 struct drm_driver 移除；高通改为在最后一个打开文件的 postclose 中调用
    ("msm/msm_drv.c", "\tcontext_close(ctx);\n}\n",
     "\tcontext_close(ctx);\n\n"
     "\t/* op13: drm_driver.lastclose is gone (6.12): the last close, as Qualcomm's 6.12 release */\n"
     "\tif (atomic_read(&dev->open_count) == 1)\n\t\tmsm_lastclose(dev);\n}\n"),
    ("msm/msm_drv.c", "\t.lastclose          = msm_lastclose,\n", ""),
    ("msm/msm_drv.c", "\t.output_poll_changed = msm_fb_output_poll_changed,\n",
     "#if (KERNEL_VERSION(6, 12, 0) > LINUX_VERSION_CODE)\n"
     "\t.output_poll_changed = msm_fb_output_poll_changed,\n#endif\n"),
    ("msm/msm_drv.c", "\t.date               = \"20130625\",\n",
     "#if (KERNEL_VERSION(6, 13, 0) > LINUX_VERSION_CODE)\n"
     "\t.date               = \"20130625\",\n#endif\n"),
    # 6.12 起若 DRM 设备的 file_operations 未声明偏移量无符号（FOP_UNSIGNED_OFFSET，取代此前
    # drm_open 自行设置的 FMODE 标志），drm_open() 会返回 -EINVAL 并触发一次 WARN，此处对齐高通 6.12 写法。
    # 缺少该标志时 /dev/dri/card0 虽存在但无法打开：composer 报 "Failed to acquire DRMMaster instance 0"，
    # SurfaceFlinger 无法启动（test-65）
    ("msm/msm_drv.c",
     "static const struct file_operations fops = {\n\t.owner              = THIS_MODULE,\n",
     "static const struct file_operations fops = {\n\t.owner              = THIS_MODULE,\n"
     "#if (KERNEL_VERSION(6, 12, 0) <= LINUX_VERSION_CODE)\n"
     "\t.fop_flags          = FOP_UNSIGNED_OFFSET,\n#endif\n"),
    # vmap()
    ("msm/msm_gem.c", "#include <linux/spinlock.h>\n",
     "#include <linux/spinlock.h>\n#include <linux/vmalloc.h>\n"),
    # of_property_for_each_u32()：6.11 移除了 prop/cur 参数
    ("msm/sde_io_util.c",
     "\tof_property_for_each_u32(pdev->dev.of_node, \"qcom,pmic-arb-address\",\n\t\t\tprop, cur, val) {",
     "\tof_property_for_each_u32(pdev->dev.of_node, \"qcom,pmic-arb-address\", val) {"),
    # platform remove() 在 6.11 改为返回 void：同步修改头文件原型，与通用替换已改的函数定义一致
    ("msm/dsi/dsi_display.h", "int dsi_display_dev_remove(struct platform_device *pdev);",
     "void dsi_display_dev_remove(struct platform_device *pdev);"),
    # 6.10 起 drm_dp_add_payload_part2() 移除 atomic state 参数
    ("msm/dp/dp_mst_drm.c",
     "\tint (*update_payload_part2)(struct drm_dp_mst_topology_mgr *mgr,\n"
     "\t\t\tstruct drm_atomic_state *state,\n"
     "\t\t\tstruct drm_dp_mst_atomic_payload *payload);\n",
     "#if (KERNEL_VERSION(6, 10, 0) <= LINUX_VERSION_CODE)\n"
     "\tint (*update_payload_part2)(struct drm_dp_mst_topology_mgr *mgr,\n"
     "\t\t\tstruct drm_dp_mst_atomic_payload *payload);\n#else\n"
     "\tint (*update_payload_part2)(struct drm_dp_mst_topology_mgr *mgr,\n"
     "\t\t\tstruct drm_atomic_state *state,\n"
     "\t\t\tstruct drm_dp_mst_atomic_payload *payload);\n#endif\n"),
    ("msm/dp/dp_mst_drm.c",
     "\tmst->mst_fw_cbs->update_payload_part2(&mst->mst_mgr, mst_state->base.state, payload);\n",
     "#if (KERNEL_VERSION(6, 10, 0) <= LINUX_VERSION_CODE)\n"
     "\tmst->mst_fw_cbs->update_payload_part2(&mst->mst_mgr, payload);\n#else\n"
     "\tmst->mst_fw_cbs->update_payload_part2(&mst->mst_mgr, mst_state->base.state, payload);\n#endif\n"),
    # 帧预期显示时间前的 kickoff 延时：剩余不足 1 ms 时下限（timeout_us - USEC_PER_MSEC，u64）下溢回绕，
    # 导致 usleep_range() 收到 min > max —— 6.13+ 会触发 WARN（sleep_timeout.c:367，test-70）且睡眠时长错乱
    ("msm/sde/sde_encoder.c",
     "\tusleep_range((timeout_us - USEC_PER_MSEC), timeout_us);\n",
     "\t/* op13: no wrap with under 1 ms left (scripts/disp_op13_fix.py) */\n"
     "\tusleep_range(timeout_us > USEC_PER_MSEC ? timeout_us - USEC_PER_MSEC : 0, timeout_us);\n"),
    # 参考仓 tp_fix.py 为其源码树的 dp_pll.c 向 Kbuild 追加了 eDP PLL；OnePlus 13 的 dp_pll.c 并不调用它们
    # （一加 display_modules.bzl 亦不构建），且不存在 edp_pll_4nm.c（触发 "No rule to make target"）
    ("msm/Kbuild",
     "\t\t\t\tdp/dp_pll_3nm.o \\\n\t\t\t\tdp/edp_pll_4nm.o \\\n\t\t\t\tdp/edp_pll_5nm.o\n",
     "\t\t\t\tdp/dp_pll_3nm.o\n# op13: no eDP PLLs here (scripts/disp_op13_fix.py)\n"),
]

# 替换所有在 platform 总线上的 iommu_present() 调用
SWEEP = ("iommu_present(&platform_bus_type)", "k618_iommu_present()")

# targets/sun.bzl 开启且对应源文件的选项（见 display_modules.bzl 的 config_srcs）
EXT_OPTIONS = ("OPLUS_FEATURE_DISPLAY", "OPLUS_FEATURE_DISPLAY_ADFR", "OPLUS_FEATURE_AP_UIR_DIMMING",
               "OPLUS_FEATURE_DISPLAY_ONSCREENFINGERPRINT", "OPLUS_FEATURE_TP_BASIC")
KBUILD_MARK = "# op13: OnePlus' display extension"


def kbuild(root):
    bzl = open(os.path.join(root, "display_modules.bzl"), encoding="utf-8").read()
    sun = open(os.path.join(root, "targets/sun.bzl"), encoding="utf-8").read()
    objs = []
    for opt in EXT_OPTIONS:
        if '"%s"' % opt not in sun:
            sys.exit("disp_op13_fix: targets/sun.bzl no longer turns on " + opt)
        m = re.search(r'"%s" : \[(.*?)\]' % opt, bzl, re.S)
        if not m:
            sys.exit("disp_op13_fix: display_modules.bzl has no sources for " + opt)
        objs += ["../" + s[:-2] + ".o" for s in re.findall(r'"([^"]+\.c)"', m.group(1))]
    path = os.path.join(root, "msm/Kbuild")
    text = open(path, encoding="utf-8").read()
    if KBUILD_MARK in text:
        return 0
    text += ("\n%s (scripts/disp_op13_fix.py): its sources as display_modules.bzl lists them\n"
             "ccflags-y += -I$(DISPLAY_ROOT)/oplus/SM8750/include -I$(DISPLAY_ROOT)/oplus/SM8750"
             " -DOPLUS_FEATURE_APDMR\nmsm_drm-y += %s\n" % (KBUILD_MARK, " ".join(objs)))
    open(path, "w", encoding="utf-8").write(text)
    return len(objs)


def main(argv):
    root = argv[1].rstrip("/")
    changed = bad = 0
    for rel, old, new in EDITS:
        path = os.path.join(root, rel)
        text = open(path, encoding="utf-8").read()
        if new and new in text or (not new and old not in text and "op13" in text):
            continue
        if text.count(old) != 1:
            print("disp_op13_fix: %s: text to change %s" % (rel, "not found" if old not in text else "not unique"))
            bad += 1
            continue
        open(path, "w", encoding="utf-8").write(text.replace(old, new, 1))
        changed += 1
    for dirpath, _dirs, files in os.walk(os.path.join(root, "msm")):
        for f in files:
            if not f.endswith(".c"):
                continue
            path = os.path.join(dirpath, f)
            text = open(path, encoding="utf-8", errors="surrogateescape").read()
            if SWEEP[0] in text:
                open(path, "w", encoding="utf-8", errors="surrogateescape").write(text.replace(*SWEEP))
                changed += 1
    n = kbuild(root)
    print("disp_op13_fix: %d changes, %d not found; OnePlus' extension: %s" %
          (changed, bad, "%d objects added" % n if n else "in the Kbuild already"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
