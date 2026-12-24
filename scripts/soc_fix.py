#!/usr/bin/env python3
"""soc_fix.py <soc> <kernel>: the SoC repo's 6.12 -> 6.18 fixes the reference port did not need
(it built canoe's module set for kalama; these are modules the OnePlus 13 loads). Run after the
reference's k618_fix618.py, on a fresh checkout each build. Idempotent."""

import os
import shutil
import subprocess
import sys

# files the SoC repo carries in a 6.12 copy where the kernel's own 6.18 one is the right source
FROM_KERNEL = [
    # the 6.12 copy's match callbacks take a non-const pointer (6.18's device_match_t: const void *)
    "drivers/hwmon/hwmon.c",
]

# (file, old, new)
EDITS = [
    # Like ACK 6.18 coresight_get_enable_clocks(), leave the PrimeCell bus clock
    # to AMBA. Only platform funnels own apb_pclk. Keep the optional ATCLK
    # independent and unwind it if probe or runtime resume fails.
    ("drivers/hwtracing/coresight/coresight-funnel.c",
     "\tdrvdata->pclk = coresight_get_enable_apb_pclk(dev);\n"
     "\tif (IS_ERR(drvdata->pclk))\n"
     "\t\treturn -ENODEV;\n",
     "\t/* AMBA owns apb_pclk from probe through runtime PM and remove. */\n"
     "\tif (!dev_is_amba(dev)) {\n"
     "\t\tdrvdata->pclk = coresight_get_enable_apb_pclk(dev);\n"
     "\t\tif (IS_ERR(drvdata->pclk)) {\n"
     "\t\t\tret = PTR_ERR(drvdata->pclk);\n"
     "\t\t\tgoto out_disable_clk;\n"
     "\t\t}\n"
     "\t}\n"),
    ("drivers/hwtracing/coresight/coresight-funnel.c",
     "\tif (ret && !IS_ERR_OR_NULL(drvdata->pclk))\n"
     "\t\tclk_disable_unprepare(drvdata->pclk);\n",
     "\tif (ret && !IS_ERR_OR_NULL(drvdata->pclk)) {\n"
     "\t\tclk_disable_unprepare(drvdata->pclk);\n"
     "\t\tclk_put(drvdata->pclk);\n"
     "\t}\n"),
    ("drivers/hwtracing/coresight/coresight-funnel.c",
     "\tstruct funnel_drvdata *drvdata = dev_get_drvdata(dev);\n\n"
     "\tif (drvdata && !IS_ERR(drvdata->atclk))\n"
     "\t\tclk_prepare_enable(drvdata->atclk);\n\n"
     "\tif (drvdata && !IS_ERR_OR_NULL(drvdata->pclk))\n"
     "\t\tclk_prepare_enable(drvdata->pclk);\n"
     "\treturn 0;\n",
     "\tstruct funnel_drvdata *drvdata = dev_get_drvdata(dev);\n"
     "\tint ret;\n\n"
     "\tif (!drvdata)\n"
     "\t\treturn 0;\n"
     "\tret = clk_prepare_enable(drvdata->pclk);\n"
     "\tif (ret || IS_ERR(drvdata->atclk))\n"
     "\t\treturn ret;\n"
     "\tret = clk_prepare_enable(drvdata->atclk);\n"
     "\tif (ret)\n"
     "\t\tclk_disable_unprepare(drvdata->pclk);\n"
     "\treturn ret;\n"),
    # GPU CoreSight consumers can veto direct-complete on their supplier.
    # With only runtime callbacks 6.18 treats the funnel as no_pm_callbacks,
    # allowing smart suspend to mark it active without a matching clock enable.
    ("drivers/hwtracing/coresight/coresight-funnel.c",
     "static const struct dev_pm_ops funnel_dev_pm_ops = {\n",
     "#ifdef CONFIG_PM_SLEEP\n"
     "static int funnel_prepare(struct device *dev)\n"
     "{\n"
     "\t/* Allow direct-complete, but preserve the runtime state if a\n"
     "\t * consumer needs system resume. Only runtime PM gates the clocks.\n"
     "\t */\n"
     "\treturn pm_runtime_suspended(dev);\n"
     "}\n"
     "#endif\n\n"
     "static const struct dev_pm_ops funnel_dev_pm_ops = {\n"
     "#ifdef CONFIG_PM_SLEEP\n"
     "\t.prepare = funnel_prepare,\n"
     "#endif\n"),
    # Probe already unwound both clocks. Do not queue runtime suspend with
    # stale driver data and a released pclk on the platform error path.
    ("drivers/hwtracing/coresight/coresight-funnel.c",
     "\tret = funnel_probe(&pdev->dev, res);\n"
     "\tpm_runtime_put(&pdev->dev);\n"
     "\tif (ret)\n"
     "\t\tpm_runtime_disable(&pdev->dev);\n",
     "\tret = funnel_probe(&pdev->dev, res);\n"
     "\tif (ret) {\n"
     "\t\tpm_runtime_disable(&pdev->dev);\n"
     "\t\tpm_runtime_set_suspended(&pdev->dev);\n"
     "\t\tpm_runtime_put_noidle(&pdev->dev);\n"
     "\t} else {\n"
     "\t\tpm_runtime_put(&pdev->dev);\n"
     "\t}\n"),
    # the OnePlus 13's alert slider (oplus_bsp_tri_key) registers as TRI_STATE_KEY_FOR_SEC too, a
    # client the OnePlus 13's own 6.6 header has after POGOPIN and the SM8850 one does not. Every user
    # of the enum (SoC, techpacks, OnePlus modules) is built from this header, so it is added here
    ("include/linux/soc/qcom/panel_event_notifier.h",
     "\tPANEL_EVENT_NOTIFIER_CLIENT_POGOPIN,\n",
     "\tPANEL_EVENT_NOTIFIER_CLIENT_POGOPIN,\n\tPANEL_EVENT_NOTIFIER_CLIENT_TRI_STATE_KEY_FOR_SEC,\n"),
    # nr_irqs is no longer exported in 6.18; irq_get_nr_irqs() is
    ("drivers/soc/qcom/gic_intr_routing.c", "i < nr_irqs;", "i < irq_get_nr_irqs();"),
    # the reference's key-manager step before the first wrapped key (ice.c, k618_ice_hwkm_setup) is
    # its 5.15 kalama driver's: the OnePlus 13's own qcom_ice and tmecom-intf have no such step
    # (tmecom-intf exports only tmecom_process_request / tmelog_process_request). On sun it blocked
    # every key (test-25, without tmecom-intf) and hung vold's first one (test-26, with it). Off,
    # with qcom_ice.k618_tpkey=1 to bring it back
    ("drivers/soc/qcom/ice.c",
     "static int k618_ice_hwkm_setup(struct qcom_ice *ice)\n{\n",
     "static bool k618_tpkey;\nmodule_param(k618_tpkey, bool, 0444);\n\n"
     "static int k618_ice_hwkm_setup(struct qcom_ice *ice)\n{\n\tif (!k618_tpkey)\n\t\treturn 0;\t/* op13: scripts/soc_fix.py */\n"),
    # sdhci-msm (stock first stage): the kernel's sdhci-cqhci.h, included first, pulls in the
    # kernel's cqhci.h, whose guard then hides the SoC's own (its cqhci_host_ops has
    # enhanced_strobe_mask, the kernel's does not) -- the SoC's first
    ("drivers/mmc/host/sdhci-msm.c",
     "#include \"drivers/mmc/host/sdhci-cqhci.h\"\n#include \"drivers/mmc/host/sdhci-pltfm.h\"\n#include \"cqhci.h\"\n",
     "#include \"cqhci.h\"\t/* op13: the SoC's, ahead of the kernel's (scripts/soc_fix.py) */\n"
     "#include \"drivers/mmc/host/sdhci-cqhci.h\"\n#include \"drivers/mmc/host/sdhci-pltfm.h\"\n"),
    # sdhci-msm: the host is device-managed since 6.16 (devm_mmc_alloc_host); sdhci_pltfm_free() is
    # gone and nothing is left to free (SoC build: "call to undeclared function 'sdhci_pltfm_free'")
    ("drivers/mmc/host/sdhci-msm.c",
     "\tsdhci_pltfm_free(pdev);\n",
     "\t/* op13: devm host (6.16+), nothing to free (scripts/soc_fix.py) */\n"),
    # the reference's Xiaomi UFS sysfs nodes (ufs-qcom-mi.c: ufs_monitor, ufscld, which Xiaomi's ROM
    # reads) do not belong on the OnePlus 13: out of the probe and remove of its storage driver
    ("drivers/ufs/host/ufs-qcom.c",
     "/* k618: the Xiaomi sysfs nodes (ufs_monitor, ufscld) the ROM reads; see that file */\n#include \"ufs-qcom-mi.c\"\n",
     "/* op13: no Xiaomi UFS nodes (scripts/soc_fix.py) */\n"),
    ("drivers/ufs/host/ufs-qcom.c",
     "\t/* k618: ufs_monitor now, ufscld once the async scan has found the device */\n"
     "\tk618_ufs_mi_probe(platform_get_drvdata(pdev));\n",
     "\t/* op13: no Xiaomi UFS nodes (scripts/soc_fix.py) */\n"),
    ("drivers/ufs/host/ufs-qcom.c", "\n\tk618_ufs_mi_remove(hba);\n\tufshcd_remove(hba);",
     "\n\tufshcd_remove(hba);\t/* op13: no Xiaomi UFS nodes */"),
    # a failed SPMI transaction: Qualcomm's copy adds a WARN_ON(1) backtrace to the error line. The
    # stock DT describes a PMIC at SID 0xd the OnePlus 13 does not have: its probe fails reading the
    # revision (-EIO, as on the stock kernel) and the backtrace came with it every boot (test-70).
    # The error line stays
    ("drivers/spmi/spmi-pmic-arb.c",
     "\t\t\t\t\t__func__, sid, addr, status, offset);\n\t\t\t\tWARN_ON(1);\n\t\t\t\treturn -EIO;\n",
     "\t\t\t\t\t__func__, sid, addr, status, offset);\n"
     "\t\t\t\t/* op13: the error line is enough (scripts/soc_fix.py) */\n\t\t\t\treturn -EIO;\n"),
    # an SMC that TrustZone parks on a wait queue: the thread waits until TrustZone wakes it, which
    # for si_core's ADCI thread (a thread lent to TrustZone) is whenever TrustZone has work for it --
    # possibly never. Uninterruptible, it was reported as hung every 2 minutes and kept the load
    # average 1 higher (test-70); TASK_IDLE is the same wait without either
    ("drivers/firmware/qcom/qcom_scm-smc.c",
     "\t\t\t\twait_for_completion(wq);\n\t\t\t\tfill_wq_resume_args(smc, smc_call_ctx);\n",
     "\t\t\t\twait_for_completion_state(wq, TASK_IDLE);\t/* op13 (scripts/soc_fix.py) */\n"
     "\t\t\t\tfill_wq_resume_args(smc, smc_call_ctx);\n"),
    # DMOF's per-CPU threads (cpudmof/N) wait for a request from its sysfs file, which may never
    # come, in TASK_KILLABLE: uninterruptible, so all eight sat in D, looked hung in every task dump
    # and kept the load average 8 higher (test-71). A kernel thread gets no SIGKILL, so TASK_IDLE
    # is the same wait without either
    ("drivers/soc/qcom/qti_dmof_scmi.c",
     "\t\twait_event_killable(fds->waitq[cpu], per_cpu(need_ack, cpu));\n",
     "\t\twait_event_idle(fds->waitq[cpu], per_cpu(need_ack, cpu));\t/* op13 (scripts/soc_fix.py) */\n"),
    # 6.18 LTS moved the Michael MIC (TKIP) from mac80211 into cfg80211: net/mac80211/michael.[ch]
    # are gone, net/wireless/michael-mic.c exports michael_mic() (include/linux/ieee80211.h), as the
    # kernel's own Makefiles build it. The SoC repo's lists of the two modules' sources follow (its
    # copies of the kernel files, and the modules' sources): "No rule to make target
    # 'net/mac80211/michael.o'" stopped every SoC module (test-72's first build)
    ("common_sources.bzl", '    "net/mac80211/michael.c",\n    "net/mac80211/michael.h",\n', ""),
    ("common_sources.bzl", '    "net/wireless/pmsr.c",\n',
     '    "net/wireless/michael-mic.c",\n    "net/wireless/pmsr.c",\n'),
    ("net/mac80211/modules.bzl",
     '            "net/mac80211/michael.c",\n            "net/mac80211/michael.h",\n', ""),
    ("net/wireless/modules.bzl", '            "net/wireless/pmsr.c",\n',
     '            "net/wireless/michael-mic.c",\n            "net/wireless/pmsr.c",\n'),
    # 6.18 LTS calls a domain's iotlb_sync only when the unmap's gather holds a range
    # (iommu_iotlb_sync(): iotlb_gather->start < end). Qualcomm's SMMU never adds one -- its page
    # tables clear the PTEs and leave the whole TLB flush to iotlb_sync -- so after 6.18.65 no unmap
    # was flushed: a reused IOVA still translated to its old page. IPA's mobile-data ring was read
    # through such a stale entry, its first TRE invalid, the channel in error as it started (test-72,
    # test-73: panic 12.6 s into boot). The unmapped range goes into the gather, and the flush runs
    # after every unmap again, as before 6.18.65
    ("drivers/iommu/arm/arm-smmu/arm-smmu.c",
     "\tret = ops->unmap_pages(ops, iova, pgsize, pgcount, gather);\n\tif (ret)\n",
     "\tret = ops->unmap_pages(ops, iova, pgsize, pgcount, gather);\n"
     "\tif (ret && gather)\t/* op13: so iommu_iotlb_sync() flushes (scripts/soc_fix.py) */\n"
     "\t\tiommu_iotlb_gather_add_range(gather, iova, ret);\n\tif (ret)\n"),
    # ColorOS 17.0.2.300's dtbo shrinks the modem's memory and disables its second DSM partition
    # (dsm_partition_2_region@89300000, the last of modem_pas' memory-regions). A disabled
    # reserved-memory node is not reserved, so its 10.5 MB go to the page allocator; this driver still
    # handed it to the modem (qcom_scm_assign_mem) when the modem started, about 9.5 s in, and the next
    # kernel or GPU access to those pages took a synchronous external abort. Disabled memory-region
    # nodes are skipped, and what was never assigned (size 0) is not taken back on stop
    # (JlANBA/op13_kernel_6.18 dee6b61, his analysis and fix)
    ("drivers/remoteproc/qcom_q6v5_pas.c",
     "\t\tif (!node) {\n"
     "\t\t\tdev_err(adsp->dev, \"missing shareable memory-region %d\\n\", offset);\n"
     "\t\t\treturn -EINVAL;\n"
     "\t\t}\n\n"
     "\t\tret = of_address_to_resource(node, 0, &r);\n",
     "\t\tif (!node) {\n"
     "\t\t\tdev_err(adsp->dev, \"missing shareable memory-region %d\\n\", offset);\n"
     "\t\t\treturn -EINVAL;\n"
     "\t\t}\n\n"
     "\t\tif (!of_device_is_available(node)) {\n"
     "\t\t\tof_node_put(node);\n"
     "\t\t\tcontinue;\n"
     "\t\t}\n\n"
     "\t\tret = of_address_to_resource(node, 0, &r);\n"),
    ("drivers/remoteproc/qcom_q6v5_pas.c",
     "\tfor (offset = 0; offset < adsp->region_assign_count; ++offset) {\n"
     "\t\tperm.vmid = QCOM_SCM_VMID_HLOS;\n",
     "\tfor (offset = 0; offset < adsp->region_assign_count; ++offset) {\n"
     "\t\tif (!adsp->region_assign_size[offset])\n"
     "\t\t\tcontinue;\n"
     "\t\tperm.vmid = QCOM_SCM_VMID_HLOS;\n"),
    # 6.18 keeps a power domain that was on at boot powered until its provider's sync_state()
    # (genpd's stay_on). genpd puts its own sync_state() in only where the provider's driver has none;
    # Qualcomm's clock controllers (gpucc, videocc, ...) all have one (qcom_cc_sync_state()), so
    # nothing ever cleared it: a GDSC the bootloader left on was never powered off at run time again.
    # As on 6.6: off when its last user is
    ("drivers/clk/qcom/gdsc.c",
     "\tif (sc->flags & ALWAYS_ON)\n\t\tsc->pd.flags |= GENPD_FLAG_ALWAYS_ON;\n",
     "\tsc->pd.flags |= GENPD_FLAG_NO_STAY_ON;\t/* op13: 6.18's stay_on */\n"
     "\tif (sc->flags & ALWAYS_ON)\n\t\tsc->pd.flags |= GENPD_FLAG_ALWAYS_ON;\n"),
    # OnePlus' haptics driver turns every dev_dbg() into dev_err(): over a thousand lines in the
    # kernel log every few minutes of vibration (JlANBA/op13_kernel_6.18 9dcbdbb)
    ("drivers/input/misc/qcom-hv-haptics.c",
     "#ifdef OPLUS_FEATURE_CHG_BASIC\n#undef dev_dbg\n#define dev_dbg dev_err\n#endif",
     "/* op13: dev_dbg() stays debug (scripts/soc_fix.py) */"),
    ("drivers/input/misc/qcom-hv-haptics.c",
     "\t\tdev_err(chip->dev, \"aac fill time %d\\n\", fill);",
     "\t\tdev_dbg(chip->dev, \"aac fill time %d\\n\", fill);"),
    # 6.18's blk-crypto calls the standard key type RAW
    ("drivers/mmc/host/cqhci-crypto.c", "profile->key_types_supported = BLK_CRYPTO_KEY_TYPE_STANDARD;",
     "profile->key_types_supported = BLK_CRYPTO_KEY_TYPE_RAW;"),
    # OnePlus Pad 2 Pro (OPD2413) Pogo Pin keyboard hooks in msm_geni_serial (ported from
    # OnePlus SM8750 CONFIG_OPLUS_POGOPIN_FUNCTION; SM8850's msm_geni_serial.c omits them)
    ("drivers/tty/serial/msm_geni_serial.c",
     "#include <uapi/linux/msm_geni_serial.h>\n",
     "#include <uapi/linux/msm_geni_serial.h>\n"
     "#include <linux/pogo_common.h>\t/* opd2413: Pogo Pin keyboard hooks (scripts/soc_fix.py) */\n"),
    ("drivers/tty/serial/msm_geni_serial.c",
     "#define CREATE_TRACE_POINTS\n#include \"serial_trace.h\"\n",
     "#define CREATE_TRACE_POINTS\n#include \"serial_trace.h\"\n\n"
     "/* opd2413: Pogo Pin keyboard hooks (scripts/soc_fix.py) */\n"
     "static struct pogo_keyboard_operations pogo_keyboard_ops = {\n"
     "\t.name = \"pogo_keyboard_ops\", .init = NULL, .write = NULL, .recv = NULL,\n"
     "\t.resume = NULL, .suspend = NULL, .remove = NULL, .check = NULL,\n"
     "};\n"
     "struct pogo_keyboard_operations *get_pogo_keyboard_operations(void);\n"
     "struct pogo_keyboard_operations *get_pogo_keyboard_operations(void)\n"
     "{\n\treturn &pogo_keyboard_ops;\n}\n"
     "EXPORT_SYMBOL_GPL(get_pogo_keyboard_operations);\n"),
    ("drivers/tty/serial/msm_geni_serial.c",
     "\tif (!xmit_size)\n\t\treturn -EPERM;\n\n"
     "\tdump_ipc(uport, msm_port->ipc_log_tx, \"DMA Tx\", tail_ptr, 0, xmit_size);\n",
     "\tif (!xmit_size)\n\t\treturn -EPERM;\n\n"
     "\tif (pogo_keyboard_ops.check && pogo_keyboard_ops.write) {\n"
     "\t\tif (pogo_keyboard_ops.check(uport))\n"
     "\t\t\tpogo_keyboard_ops.write(NULL, 1);\n"
     "\t}\n\n"
     "\tdump_ipc(uport, msm_port->ipc_log_tx, \"DMA Tx\", tail_ptr, 0, xmit_size);\n"),
    ("drivers/tty/serial/msm_geni_serial.c",
     "\ttport = &uport->state->port;\n"
     "\tret = tty_insert_flip_string(tport, (unsigned char *)(msm_port->rx_buf), rx_bytes);\n",
     "\tif (pogo_keyboard_ops.check && pogo_keyboard_ops.recv) {\n"
     "\t\tif (pogo_keyboard_ops.check(uport))\n"
     "\t\t\tpogo_keyboard_ops.recv((char *)(msm_port->rx_buf), rx_bytes);\n"
     "\t}\n"
     "\ttport = &uport->state->port;\n"
     "\tret = tty_insert_flip_string(tport, (unsigned char *)(msm_port->rx_buf), rx_bytes);\n"),
    ("drivers/tty/serial/msm_geni_serial.c",
     "\t\t\tif (msm_port->uart_error == SOC_ERROR_START_TX_IOS_SOC_RFR_HIGH) {\n"
     "\t\t\t\t/* Reset SOC_RFR_HIGH error code if DMA TX is success */\n"
     "\t\t\t\tmsm_geni_update_uart_error_code(msm_port, UART_ERROR_DEFAULT);\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t}\n"
     "\tif (m_irq_status & (M_CMD_CANCEL_EN | M_CMD_ABORT_EN))\n",
     "\t\t\tif (msm_port->uart_error == SOC_ERROR_START_TX_IOS_SOC_RFR_HIGH) {\n"
     "\t\t\t\t/* Reset SOC_RFR_HIGH error code if DMA TX is success */\n"
     "\t\t\t\tmsm_geni_update_uart_error_code(msm_port, UART_ERROR_DEFAULT);\n"
     "\t\t\t}\n"
     "\t\t\tif (pogo_keyboard_ops.check && pogo_keyboard_ops.write) {\n"
     "\t\t\t\tif (pogo_keyboard_ops.check(uport))\n"
     "\t\t\t\t\tpogo_keyboard_ops.write(NULL, 0);\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t}\n"
     "\tif (m_irq_status & (M_CMD_CANCEL_EN | M_CMD_ABORT_EN))\n"),
    ("drivers/tty/serial/msm_geni_serial.c",
     "\tUART_LOG_DBG(msm_port->ipc_log_misc, uport->dev, \"%s: %d\\n\", __func__, true);\n"
     "\tmsm_port->port_state = UART_PORT_SHUTDOWN_IN_PROGRESS;\n",
     "\tif (pogo_keyboard_ops.check && pogo_keyboard_ops.init) {\n"
     "\t\tif (pogo_keyboard_ops.check(uport))\n"
     "\t\t\tpogo_keyboard_ops.init(uport, 0);\n"
     "\t}\n\n"
     "\tUART_LOG_DBG(msm_port->ipc_log_misc, uport->dev, \"%s: %d\\n\", __func__, true);\n"
     "\tmsm_port->port_state = UART_PORT_SHUTDOWN_IN_PROGRESS;\n"),
    ("drivers/tty/serial/msm_geni_serial.c",
     "\tif (likely(!uart_console(uport)))\n"
     "\t\tmsm_geni_serial_power_off(&msm_port->uport);\n"
     "\tUART_LOG_DBG(msm_port->ipc_log_misc, uport->dev, \"%s: ret:%d\\n\", __func__, ret);\n\n"
     "\treturn ret;\n",
     "\tif (likely(!uart_console(uport)))\n"
     "\t\tmsm_geni_serial_power_off(&msm_port->uport);\n"
     "\tUART_LOG_DBG(msm_port->ipc_log_misc, uport->dev, \"%s: ret:%d\\n\", __func__, ret);\n\n"
     "\tif (pogo_keyboard_ops.check && pogo_keyboard_ops.init) {\n"
     "\t\tif (pogo_keyboard_ops.check(uport))\n"
     "\t\t\tpogo_keyboard_ops.init(uport, 1);\n"
     "\t}\n\n"
     "\treturn ret;\n"),
    # SM8750 TZ expects QCOM_SCM_BOOT_SDI_CONFIG (0x0109) as an ARM_SMCCC_FAST_CALL (atomic SCM
    # call, 0xC2000109), matching OnePlus SM8750 qcom_scm.c. SM8850 switched qcom_scm_disable_sdi()
    # to non-atomic qcom_scm_call() (ARM_SMCCC_STD_CALL, 0x42000109), which fails silently on
    # SM8750 TZ and leaves SDI armed so every software reboot drops into 05c6:900e crashdump mode.
    ("drivers/firmware/qcom/qcom_scm.c",
     "int qcom_scm_disable_sdi(void)\n"
     "{\n"
     "\tint ret;\n"
     "\tstruct qcom_scm_desc desc = {\n"
     "\t\t.svc = QCOM_SCM_SVC_BOOT,\n"
     "\t\t.cmd = QCOM_SCM_BOOT_SDI_CONFIG,\n"
     "\t\t.args[0] = 1, /* Disable watchdog debug */\n"
     "\t\t.args[1] = 0, /* Disable SDI */\n"
     "\t\t.arginfo = QCOM_SCM_ARGS(2),\n"
     "\t\t.owner = ARM_SMCCC_OWNER_SIP,\n"
     "\t};\n"
     "\tstruct qcom_scm_res res;\n\n"
     "\tret = qcom_scm_clk_enable();\n"
     "\tif (ret)\n"
     "\t\treturn ret;\n"
     "\tret = qcom_scm_call(__scm->dev, &desc, &res);\n\n"
     "\tqcom_scm_clk_disable();\n\n"
     "\treturn ret ? : res.result[0];\n"
     "}\n",
     "int qcom_scm_disable_sdi(void)\n"
     "{\n"
     "\tint ret;\n"
     "\tstruct qcom_scm_desc desc = {\n"
     "\t\t.svc = QCOM_SCM_SVC_BOOT,\n"
     "\t\t.cmd = QCOM_SCM_BOOT_SDI_CONFIG,\n"
     "\t\t.args[0] = 1, /* Disable watchdog debug */\n"
     "\t\t.args[1] = 0, /* Disable SDI */\n"
     "\t\t.arginfo = QCOM_SCM_ARGS(2),\n"
     "\t\t.owner = ARM_SMCCC_OWNER_SIP,\n"
     "\t};\n\n"
     "\t/* opd2413/sm8750: SDI disable is an atomic FAST_CALL SMC (0xC2000109) (scripts/soc_fix.py) */\n"
     "\tret = qcom_scm_call_atomic(__scm ? __scm->dev : NULL, &desc, NULL);\n"
     "\tif (ret)\n"
     "\t\tpr_err(\"Failed to disable secure wdog debug: %d\\n\", ret);\n\n"
     "\treturn ret;\n"
     "}\n"),
    # Also clear DLOAD + disable SDI in the atomic restart handler (prio 130, right before
    # psci_sys_reset prio 129) so emergency/forced restarts work cleanly too, while preserving EDL.
    ("drivers/firmware/qcom/qcom_scm.c",
     "\tstruct qcom_scm *scm = container_of(this, struct qcom_scm, restart_nb);\n"
     "\tchar *cmd = ptr;\n\n"
     "\tif ((reboot_mode == REBOOT_WARM &&\n",
     "\tstruct qcom_scm *scm = container_of(this, struct qcom_scm, restart_nb);\n"
     "\tchar *cmd = ptr;\n\n"
     "\t/* opd2413/sm8750: clear DLOAD & disable SDI via atomic SMC before PSCI reset (scripts/soc_fix.py) */\n"
     "\tif (cmd && !strcmp(cmd, \"edl\")) {\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_EDL);\n"
     "\t\treboot_mode = REBOOT_WARM;\n"
     "\t} else {\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_NODUMP);\n"
     "\t\tqcom_scm_disable_sdi();\n"
     "\t\tif (oops_in_progress)\n"
     "\t\t\treboot_mode = REBOOT_WARM;\n"
     "\t}\n\n"
     "\tif ((reboot_mode == REBOOT_WARM &&\n"),
    # Clear XBL's default TCSR 0x20 (MINIDUMP) cookie at probe when download_mode is off so
    # unexpected panics/watchdog bites warm-reboot into Android (preserving ramoops in pstore)
    # instead of stalling in 05c6:900e CrashDump (where forced hard-reset wipes DRAM).
    ("drivers/firmware/qcom/qcom_scm.c",
     "\tif (download_mode)\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_FULLDUMP);\n",
     "\tif (download_mode)\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_FULLDUMP);\n"
     "\telse\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_NODUMP);\n"),
    # Do not let qcom_wdt_core's restart handler (prio 255) force a watchdog bite on panic before
    # qcom_scm_do_restart (prio 130) can clear DLOAD/SDI and issue a clean warm reset for pstore.
    ("drivers/soc/qcom/qcom_wdt_core.c",
     "\tif (WDOG_BITE_ON_PANIC && wdog_dd->in_panic) {\n",
     "\tif (0 && WDOG_BITE_ON_PANIC && wdog_dd->in_panic) {\n"),
    # Always clear Qualcomm's DLOAD cookie and disable SDI on clean shutdown/reboot (without loading
    # qcom-dload-mode.ko in first stage, which hangs boot on OPD2413), before halting the SPMI PMIC
    # arbiter so normal restarts do not drop into 05c6:900e crashdump mode.
    ("drivers/firmware/qcom/qcom_scm.c",
     "\tidr_destroy(&__scm->waitq.idr);\n"
     "\tqcom_scm_disable_sdi();\n"
     "\tqcom_scm_halt_spmi_pmic_arbiter();\n"
     "\t/* Clean shutdown, disable download mode to allow normal restart */\n"
     "\tif (download_mode)\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_NODUMP);\n",
     "\tidr_destroy(&__scm->waitq.idr);\n"
     "\t/* opd2413: always clear DLOAD cookie & disable SDI before halting SPMI (scripts/soc_fix.py) */\n"
     "\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_NODUMP);\n"
     "\tqcom_scm_disable_sdi();\n"
     "\tqcom_scm_halt_spmi_pmic_arbiter();\n"),
    # OnePlus Pad 2 Pro (OPD2413, ro.carrier=wifi-only) uses standard usb_f_rndis (rndis.rndis)
    # for USB tethering, built into GKI via CONFIG_USB_CONFIGFS_RNDIS=y (tools/config_gki.sh).
    # Drop the duplicate rndis.c from SM8850's usb_f_gsi so usb_f_gsi.ko imports the identical
    # rndis_* symbols from vmlinux instead of colliding in modpost (matching stock 6.6's split).
    ("drivers/usb/gadget/function/modules.bzl",
     '            "drivers/usb/gadget/function/rndis.c",\n',
     '            # opd2413: rndis.c is built into GKI via CONFIG_USB_CONFIGFS_RNDIS=y (scripts/soc_fix.py)\n'),
]

# files the generic 6.18 API rules (scripts/vendor_fix618.py) are run on: SoC modules the stock
# lists load that only those changes keep from building (const bin_attribute, devm_gpio_request)
VENDOR_FIX = ["drivers/soc/qcom/qfprom-sys.c", "drivers/spi/q2spi-msm-geni.c"]


def main(argv):
    soc, kernel = argv[1], argv[2]
    n = 0
    for rel in FROM_KERNEL:
        src, dst = os.path.join(kernel, rel), os.path.join(soc, rel)
        if open(src, "rb").read() != open(dst, "rb").read():
            shutil.copyfile(src, dst)
            n += 1
    for rel, old, new in EDITS:
        path = os.path.join(soc, rel)
        text = open(path, encoding="utf-8", errors="surrogateescape").read()
        # (made already: the new text is there; for a removal, the old text is gone)
        if new and new in text:
            continue
        if old in text:
            open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text.replace(old, new))
            n += 1
        elif new:
            print(f"soc_fix: {rel}: text to change not found", file=sys.stderr)
            return 1
    # the generic 6.18 API rules, on the files that need them only
    vf = [os.path.join(soc, rel) for rel in VENDOR_FIX if os.path.exists(os.path.join(soc, rel))]
    if vf:
        subprocess.run([sys.executable, "-I", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "vendor_fix618.py")] + vf, check=True)
    print(f"soc_fix: {n} changes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
