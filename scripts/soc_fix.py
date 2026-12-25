#!/usr/bin/env python3
"""soc_fix.py <soc> <kernel>：参考移植未涉及的 SoC 仓库 6.12 -> 6.18 适配修复
（参考仓为 kalama 构建 canoe 模块集，此处针对 OnePlus 13 实际加载的模块）。每次构建在全新检出
上于参考仓 k618_fix618.py 之后执行。具备幂等性。"""

import os
import shutil
import subprocess
import sys

# SoC 仓库自带 6.12 副本、但应直接采用内核自带 6.18 版本的文件
FROM_KERNEL = [
    # 6.12 副本的 match 回调接收非 const 指针（6.18 的 device_match_t 要求 const void *）
    "drivers/hwmon/hwmon.c",
]

# (文件, 旧文本, 新文本)
EDITS = [
    # 与 ACK 6.18 的 coresight_get_enable_clocks() 一致，将 PrimeCell 总线时钟交由 AMBA 管理。
    # 仅 platform funnel 自行持有 apb_pclk；可选的 ATCLK 保持独立，并在 probe 或 runtime resume 失败时回滚。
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
    # GPU CoreSight 消费者可能否决其供应方的 direct-complete。
    # 若仅提供 runtime 回调，6.18 会将该 funnel 视为 no_pm_callbacks，
    # 导致 smart suspend 将其标为 active 却缺少对应的时钟使能。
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
    # probe 失败路径已回滚两路时钟；避免在 platform 错误路径上带着陈旧 driver data 和已释放的 pclk 排队 runtime suspend。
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
    # OnePlus 13 的三段式开关（oplus_bsp_tri_key）还会注册为 TRI_STATE_KEY_FOR_SEC，
    # 该枚举值在 OnePlus 13 自带 6.6 头文件中位于 POGOPIN 之后，而 SM8850 头文件中缺失。
    # 所有使用者（SoC、techpack、一加模块）均基于此头文件编译，因此在此补齐
    ("include/linux/soc/qcom/panel_event_notifier.h",
     "\tPANEL_EVENT_NOTIFIER_CLIENT_POGOPIN,\n",
     "\tPANEL_EVENT_NOTIFIER_CLIENT_POGOPIN,\n\tPANEL_EVENT_NOTIFIER_CLIENT_TRI_STATE_KEY_FOR_SEC,\n"),
    # 6.18 不再导出 nr_irqs，改用 irq_get_nr_irqs()
    ("drivers/soc/qcom/gic_intr_routing.c", "i < nr_irqs;", "i < irq_get_nr_irqs();"),
    # 参考仓在首个 wrapped key 之前执行的 key-manager 步骤（ice.c 中 k618_ice_hwkm_setup）源自 5.15 kalama 驱动：
    # OnePlus 13 自带的 qcom_ice 与 tmecom-intf 并无此步骤（tmecom-intf 仅导出 tmecom_process_request /
    # tmelog_process_request）。在 sun 上该步骤会阻塞所有密钥（test-25，无 tmecom-intf）或卡死 vold 首个请求
    # （test-26，有 tmecom-intf）。默认关闭，可通过 qcom_ice.k618_tpkey=1 重新启用
    ("drivers/soc/qcom/ice.c",
     "static int k618_ice_hwkm_setup(struct qcom_ice *ice)\n{\n",
     "static bool k618_tpkey;\nmodule_param(k618_tpkey, bool, 0444);\n\n"
     "static int k618_ice_hwkm_setup(struct qcom_ice *ice)\n{\n\tif (!k618_tpkey)\n\t\treturn 0;\t/* op13: scripts/soc_fix.py */\n"),
    # sdhci-msm（原厂第一阶段）：若先包含内核的 sdhci-cqhci.h，会带入内核版 cqhci.h，其头文件保护宏
    # 会屏蔽 SoC 自带版本（后者 cqhci_host_ops 含 enhanced_strobe_mask，内核版无）——调整为先包含 SoC 版
    ("drivers/mmc/host/sdhci-msm.c",
     "#include \"drivers/mmc/host/sdhci-cqhci.h\"\n#include \"drivers/mmc/host/sdhci-pltfm.h\"\n#include \"cqhci.h\"\n",
     "#include \"cqhci.h\"\t/* op13: the SoC's, ahead of the kernel's (scripts/soc_fix.py) */\n"
     "#include \"drivers/mmc/host/sdhci-cqhci.h\"\n#include \"drivers/mmc/host/sdhci-pltfm.h\"\n"),
    # sdhci-msm：自 6.16 起 host 改为 devm 托管（devm_mmc_alloc_host），sdhci_pltfm_free() 已移除且无需手动释放
    # （SoC 构建报错："call to undeclared function 'sdhci_pltfm_free'"）
    ("drivers/mmc/host/sdhci-msm.c",
     "\tsdhci_pltfm_free(pdev);\n",
     "\t/* op13: devm host (6.16+), nothing to free (scripts/soc_fix.py) */\n"),
    # 参考仓的小米 UFS sysfs 节点（ufs-qcom-mi.c：ufs_monitor、ufscld，供小米 ROM 读取）不适用于 OnePlus 13：
    # 从存储驱动的 probe 与 remove 中移除
    ("drivers/ufs/host/ufs-qcom.c",
     "/* k618: the Xiaomi sysfs nodes (ufs_monitor, ufscld) the ROM reads; see that file */\n#include \"ufs-qcom-mi.c\"\n",
     "/* op13: no Xiaomi UFS nodes (scripts/soc_fix.py) */\n"),
    ("drivers/ufs/host/ufs-qcom.c",
     "\t/* k618: ufs_monitor now, ufscld once the async scan has found the device */\n"
     "\tk618_ufs_mi_probe(platform_get_drvdata(pdev));\n",
     "\t/* op13: no Xiaomi UFS nodes (scripts/soc_fix.py) */\n"),
    ("drivers/ufs/host/ufs-qcom.c", "\n\tk618_ufs_mi_remove(hba);\n\tufshcd_remove(hba);",
     "\n\tufshcd_remove(hba);\t/* op13: no Xiaomi UFS nodes */"),
    # SPMI 事务失败时，高通副本在错误日志后额外加了 WARN_ON(1) 堆栈回溯。原厂 DT 在 SID 0xd 描述了
    # OnePlus 13 并不存在的 PMIC：其 probe 读取 revision 失败（-EIO，与原厂内核一致），每次开机都会
    # 伴随堆栈警告（test-70）。保留错误日志即可
    ("drivers/spmi/spmi-pmic-arb.c",
     "\t\t\t\t\t__func__, sid, addr, status, offset);\n\t\t\t\tWARN_ON(1);\n\t\t\t\treturn -EIO;\n",
     "\t\t\t\t\t__func__, sid, addr, status, offset);\n"
     "\t\t\t\t/* op13: the error line is enough (scripts/soc_fix.py) */\n\t\t\t\treturn -EIO;\n"),
    # TrustZone 挂起在等待队列上的 SMC：线程一直等待直至 TrustZone 唤醒；对 si_core 的 ADCI 线程
    # （借调给 TrustZone 的线程）而言，可能长期无任务。处于不可中断睡眠时每 2 分钟触发一次 hung 告警，
    # 并使平均负载虚高 1（test-70）；改用 TASK_IDLE 可实现同等等待且无上述副作用
    ("drivers/firmware/qcom/qcom_scm-smc.c",
     "\t\t\t\twait_for_completion(wq);\n\t\t\t\tfill_wq_resume_args(smc, smc_call_ctx);\n",
     "\t\t\t\twait_for_completion_state(wq, TASK_IDLE);\t/* op13 (scripts/soc_fix.py) */\n"
     "\t\t\t\tfill_wq_resume_args(smc, smc_call_ctx);\n"),
    # DMOF 的 per-CPU 线程（cpudmof/N）以 TASK_KILLABLE 等待 sysfs 请求（可能永不到来）：因属不可中断
    # 等待，全部 8 个线程长期处于 D 状态，每次任务转储都像卡死且使平均负载虚高 8（test-71）。内核线程
    # 不会收到 SIGKILL，改用 TASK_IDLE 等价且消除误报
    ("drivers/soc/qcom/qti_dmof_scmi.c",
     "\t\twait_event_killable(fds->waitq[cpu], per_cpu(need_ack, cpu));\n",
     "\t\twait_event_idle(fds->waitq[cpu], per_cpu(need_ack, cpu));\t/* op13 (scripts/soc_fix.py) */\n"),
    # 6.18 LTS 将 Michael MIC（TKIP）从 mac80211 迁移到 cfg80211：net/mac80211/michael.[ch] 已移除，
    # 改由 net/wireless/michael-mic.c 导出 michael_mic()（include/linux/ieee80211.h），与内核自身 Makefile 一致。
    # 同步更新 SoC 仓库中这两个模块的源文件清单（否则 "No rule to make target 'net/mac80211/michael.o'"
    # 会阻断所有 SoC 模块编译，见 test-72 首次构建）
    ("common_sources.bzl", '    "net/mac80211/michael.c",\n    "net/mac80211/michael.h",\n', ""),
    ("common_sources.bzl", '    "net/wireless/pmsr.c",\n',
     '    "net/wireless/michael-mic.c",\n    "net/wireless/pmsr.c",\n'),
    ("net/mac80211/modules.bzl",
     '            "net/mac80211/michael.c",\n            "net/mac80211/michael.h",\n', ""),
    ("net/wireless/modules.bzl", '            "net/wireless/pmsr.c",\n',
     '            "net/wireless/michael-mic.c",\n            "net/wireless/pmsr.c",\n'),
    # 6.18 LTS 仅在 unmap 的 gather 包含有效范围时才调用 domain 的 iotlb_sync
    # （iommu_iotlb_sync()：要求 iotlb_gather->start < end）。高通 SMMU 从未填入范围——其页表仅清除 PTE，
    # 将整个 TLB 刷新交给 iotlb_sync——导致 6.18.65 之后所有 unmap 均未刷新，复用的 IOVA 仍命中旧页。
    # IPA 移动数据环因此读到陈旧表项、首个 TRE 非法、通道一启动即报错（test-72、test-73：开机 12.6s panic）。
    # 将已 unmap 的范围加入 gather 后，每次 unmap 恢复刷新，与 6.18.65 前一致
    ("drivers/iommu/arm/arm-smmu/arm-smmu.c",
     "\tret = ops->unmap_pages(ops, iova, pgsize, pgcount, gather);\n\tif (ret)\n",
     "\tret = ops->unmap_pages(ops, iova, pgsize, pgcount, gather);\n"
     "\tif (ret && gather)\t/* op13: so iommu_iotlb_sync() flushes (scripts/soc_fix.py) */\n"
     "\t\tiommu_iotlb_gather_add_range(gather, iova, ret);\n\tif (ret)\n"),
    # ColorOS 17.0.2.300 的 dtbo 缩减了 modem 内存并禁用了第二个 DSM 分区
    # （dsm_partition_2_region@89300000，modem_pas 的最后一个 memory-regions）。被禁用的 reserved-memory
    # 节点不会被保留，其 10.5 MB 会进入页分配器；但本驱动在 modem 启动（约开机 9.5s）时仍将其分配给 modem
    # （qcom_scm_assign_mem），随后内核或 GPU 访问这些页即触发 synchronous external abort。
    # 此处跳过已禁用的 memory-region 节点，停止时也不回收从未分配（size 为 0）的区域
    # （源自 JlANBA/op13_kernel_6.18 dee6b61 的分析与修复）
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
    # 6.18 会保持启动时已上电的电源域常开，直到其提供方触发 sync_state()（genpd 的 stay_on）。
    # genpd 仅在提供方驱动无自定义 sync_state() 时安装默认回调；但高通时钟控制器（gpucc、videocc 等）
    # 均自带 qcom_cc_sync_state()，导致 stay_on 永远不会被清除：bootloader 留着上电的 GDSC 运行时再也
    # 无法下电。恢复 6.6 行为：最后一个使用者释放时即下电
    ("drivers/clk/qcom/gdsc.c",
     "\tif (sc->flags & ALWAYS_ON)\n\t\tsc->pd.flags |= GENPD_FLAG_ALWAYS_ON;\n",
     "\tsc->pd.flags |= GENPD_FLAG_NO_STAY_ON;\t/* op13: 6.18's stay_on */\n"
     "\tif (sc->flags & ALWAYS_ON)\n\t\tsc->pd.flags |= GENPD_FLAG_ALWAYS_ON;\n"),
    # 一加马达驱动将所有 dev_dbg() 重定义为 dev_err()：震动几分钟即在内核日志刷出上千行（JlANBA/op13_kernel_6.18 9dcbdbb）
    ("drivers/input/misc/qcom-hv-haptics.c",
     "#ifdef OPLUS_FEATURE_CHG_BASIC\n#undef dev_dbg\n#define dev_dbg dev_err\n#endif",
     "/* op13: dev_dbg() stays debug (scripts/soc_fix.py) */"),
    ("drivers/input/misc/qcom-hv-haptics.c",
     "\t\tdev_err(chip->dev, \"aac fill time %d\\n\", fill);",
     "\t\tdev_dbg(chip->dev, \"aac fill time %d\\n\", fill);"),
    # 6.18 的 blk-crypto 将标准密钥类型更名为 RAW
    ("drivers/mmc/host/cqhci-crypto.c", "profile->key_types_supported = BLK_CRYPTO_KEY_TYPE_STANDARD;",
     "profile->key_types_supported = BLK_CRYPTO_KEY_TYPE_RAW;"),
    # OnePlus Pad 2 Pro（OPD2413）在 msm_geni_serial 中的 Pogo Pin 键盘钩子（移植自一加 SM8750 的
    # CONFIG_OPLUS_POGOPIN_FUNCTION；SM8850 的 msm_geni_serial.c 缺失这部分代码）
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
    # SM8750 TZ 要求 QCOM_SCM_BOOT_SDI_CONFIG（0x0109）走 ARM_SMCCC_FAST_CALL（原子 SCM 调用 0xC2000109），
    # 与一加 SM8750 qcom_scm.c 一致。SM8850 将 qcom_scm_disable_sdi() 改成了非原子 qcom_scm_call()
    # （ARM_SMCCC_STD_CALL，0x42000109），在 SM8750 TZ 上会静默失败并保留 SDI 武装，导致每次软重启掉进
    # 05c6:900e crashdump 模式。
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
    # 同时在原子 restart 回调（优先级 130，紧靠优先级 129 的 psci_sys_reset 之前）中清除 DLOAD 并关闭 SDI，
    # 保证紧急/强制重启也能干净复位，同时保留 EDL 模式。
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
    # 当 download_mode 关闭时，在 probe 阶段清除 XBL 默认写入的 TCSR 0x20（MINIDUMP）标记，
    # 使意外 panic/看门狗触发时执行热重启回到 Android（保留 pstore 中的 ramoops），
    # 而非停在 05c6:900e CrashDump（强行硬复位会清空 DRAM）。
    ("drivers/firmware/qcom/qcom_scm.c",
     "\tif (download_mode)\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_FULLDUMP);\n",
     "\tif (download_mode)\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_FULLDUMP);\n"
     "\telse\n"
     "\t\tqcom_scm_set_download_mode(QCOM_DOWNLOAD_NODUMP);\n"),
    # 阻止 qcom_wdt_core 的 restart 回调（优先级 255）在 panic 时抢在 qcom_scm_do_restart（优先级 130）
    # 清除 DLOAD/SDI 并发起干净热重启（保留 pstore）之前强制触发看门狗 bite。
    ("drivers/soc/qcom/qcom_wdt_core.c",
     "\tif (WDOG_BITE_ON_PANIC && wdog_dd->in_panic) {\n",
     "\tif (0 && WDOG_BITE_ON_PANIC && wdog_dd->in_panic) {\n"),
    # 正常关机/重启时始终在停止 SPMI PMIC 仲裁器之前清除高通 DLOAD cookie 并关闭 SDI
    # （无需在第一阶段加载 qcom-dload-mode.ko，该模块会导致 OPD2413 卡死开机），避免正常重启掉入
    # 05c6:900e crashdump 模式。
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
    # OnePlus Pad 2 Pro（OPD2413，ro.carrier=wifi-only）通过标准 usb_f_rndis（rndis.rndis）提供 USB 网络共享，
    # 已由 CONFIG_USB_CONFIGFS_RNDIS=y 编入 GKI（tools/config_gki.sh）。
    # 从 SM8850 的 usb_f_gsi 中移除重复的 rndis.c，让 usb_f_gsi.ko 直接从 vmlinux 导入相同的 rndis_* 符号，
    # 避免 modpost 符号冲突（与原厂 6.6 拆分方式一致）。
    ("drivers/usb/gadget/function/modules.bzl",
     '            "drivers/usb/gadget/function/rndis.c",\n',
     '            # opd2413: rndis.c is built into GKI via CONFIG_USB_CONFIGFS_RNDIS=y (scripts/soc_fix.py)\n'),
]

# 需应用通用 6.18 API 修复规则（scripts/vendor_fix618.py）的文件：原厂清单加载的 SoC 模块中，
# 仅因这些 API 变更无法编译的文件（const bin_attribute、devm_gpio_request）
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
        # （已应用判定：替换时新文本已存在；删除时旧文本已消失）
        if new and new in text:
            continue
        if old in text:
            open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text.replace(old, new))
            n += 1
        elif new:
            print(f"soc_fix: {rel}: text to change not found", file=sys.stderr)
            return 1
    # 仅对需要的文件运行通用 6.18 API 修复规则
    vf = [os.path.join(soc, rel) for rel in VENDOR_FIX if os.path.exists(os.path.join(soc, rel))]
    if vf:
        subprocess.run([sys.executable, "-I", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "vendor_fix618.py")] + vf, check=True)
    print(f"soc_fix: {n} changes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
