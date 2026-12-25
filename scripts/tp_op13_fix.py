#!/usr/bin/env python3
"""tp_op13_fix.py <techpack root>：本移植专属的 techpack 修复（sun 配置编译了参考仓 kalama
未编译的代码），在 scripts/tp_fix.py 之后应用。具备幂等性。"""

import os
import re
import sys

# (文件, 旧文本, 新文本)
EDITS = [
    # FastRPC：OnePlus 13 的 DT（sun）使用旧式 DSP 命名——label 为 "adsp"/"cdsp"，无 dsp-type 和
    # instance-id——SM8850 驱动因此拒绝全部通道（"DSP label adsp specified in DT is invalid" 无限重试：
    # test-46 刷爆 pstore，DSP 完全失联）。按驱动保留的旧域映射处理：LPASS 0 = adsp、NSP 0 = cdsp、
    # NSP 1 = cdsp1、SDSP 0 = slpi，使用户空间保持原 domain id。
    ("dsp-kernel/dsp/fastrpc.c",
     "\t/* Validate the label retrieved from DT */\n\tfor (int i = 1; i < FASTRPC_MAX_DSP_TYPE; i++) {\n",
     "\t/* op13: the OnePlus 13's DT labels (scripts/tp_op13_fix.py) */\n"
     "\tif (!of_property_present(rdev->of_node, \"dsp-type\")) {\n"
     "\t\tstatic const struct { const char *old, *label; u32 type, instance; } k618_legacy[] = {\n"
     "\t\t\t{ \"adsp\", \"lpass\", FASTRPC_LPASS, 0 }, { \"cdsp\", \"nsp\", FASTRPC_NSP, 0 },\n"
     "\t\t\t{ \"cdsp1\", \"nsp\", FASTRPC_NSP, 1 }, { \"sdsp\", \"sdsp\", FASTRPC_SDSP, 0 },\n"
     "\t\t\t{ \"slpi\", \"sdsp\", FASTRPC_SDSP, 0 },\n"
     "\t\t};\n\n"
     "\t\tfor (int i = 0; i < ARRAY_SIZE(k618_legacy); i++) {\n"
     "\t\t\tif (strcmp(label, k618_legacy[i].old))\n\t\t\t\tcontinue;\n"
     "\t\t\terr = fastrpc_add_domain_to_table(domain, k618_legacy[i].type,\n"
     "\t\t\t\t\tk618_legacy[i].label, k618_legacy[i].instance);\n"
     "\t\t\tif (err < 0)\n"
     "\t\t\t\tdev_err(rdev, \"Error %d: %s: failed to add legacy domain %s\\n\",\n"
     "\t\t\t\t\terr, __func__, label);\n"
     "\t\t\treturn err;\n\t\t}\n\t}\n\n"
     "\t/* Validate the label retrieved from DT */\n\tfor (int i = 1; i < FASTRPC_MAX_DSP_TYPE; i++) {\n"),
    # 显示：OnePlus 13 屏幕的多组命令集（各模式时序切换、PWM 切换、AOD PWM）采用 "dsi_hs_sync1_mode"，
    # 该状态由一加未公开的显示扩展解析。此处编译的高通原生解析器会拒绝该状态，释放 cmds 数组却未清零
    # count，导致亮屏后首次时序切换解引用 NULL（test-56：dsi_panel_switch -> dsi_panel_tx_cmd_set panic，
    # 整机死机）。此处按高速模式发送（"sync1" 时序为扩展特性），解析失败时将 count 清零以便安全跳过。
    ("display-drivers/msm/dsi/dsi_panel.c",
     '\t} else if (!strcmp(state, "dsi_hs_mode")) {\n\t\tcmd->state = DSI_CMD_SET_STATE_HS;\n\t} else {\n',
     '\t} else if (!strcmp(state, "dsi_hs_mode") ||\n'
     '\t\t   !strcmp(state, "dsi_hs_sync1_mode")) {\t/* op13: OnePlus\' (scripts/tp_op13_fix.py) */\n'
     '\t\tcmd->state = DSI_CMD_SET_STATE_HS;\n\t} else {\n'),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "error_free_mem:\n\tkfree(cmd->cmds);\n\tcmd->cmds = NULL;\nerror:\n\treturn rc;\n",
     "error_free_mem:\n\tkfree(cmd->cmds);\n\tcmd->cmds = NULL;\n"
     "\tcmd->count = 0;\t/* op13: no commands, nothing to send (scripts/tp_op13_fix.py) */\n"
     "error:\n\treturn rc;\n"),
    # 亮度：OnePlus 13 的 composer 每帧通过 connector 属性 "sync_backlight_level" 设置亮度
    # （test-57："not have SYNC_BACKLIGHT_LEVEL prop" 报错约 1000 次），该属性仅由一加未公开的显示扩展
    # 安装并生效（参考 OnePlus 12 源码 LineageOS sm8650-modules sde_encoder.c：oplus_sync_panel_brightness_v2
    # 在 kickoff 时写入背光设备）。缺少它会导致每次亮屏与 AOD 切换都丢失用户设定亮度（面板会重置亮度）。
    # 此处安装该属性并在 dirty connector 属性提交时应用：值变化时生效，且在每次面板电源状态切换
    # （enable、进入 AOD 的 LP1/LP2、退出 AOD 的 NOLP，在 dsi_panel.c 中计数）后重施一次。
    ("display-drivers/msm/msm_drv.h",
     "#ifdef OPLUS_FEATURE_DISPLAY\n\t// Prop to store sync panel backlight level\n\tCONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL,\n"
     "\tCONNECTOR_PROP_SET_OSC_STATUS,\n\tCONNECTOR_PROP_UPDATE_PANEL_APL_VALUE,\n#endif /* OPLUS_FEATURE_DISPLAY */\n",
     "\t/* op13: always (scripts/tp_op13_fix.py) */\n\t// Prop to store sync panel backlight level\n"
     "\tCONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL,\n"
     "\tCONNECTOR_PROP_SET_OSC_STATUS,\n\tCONNECTOR_PROP_UPDATE_PANEL_APL_VALUE,\n"),
    ("display-drivers/msm/sde/sde_connector.c",
     "#ifdef OPLUS_FEATURE_DISPLAY\n\t\tmsm_property_install_volatile_range(&c_conn->property_info, \"sync_backlight_level\",\n",
     "#ifndef OPLUS_FEATURE_DISPLAY\t/* op13: the OnePlus composer's level (scripts/tp_op13_fix.py) */\n"
     "\t\tmsm_property_install_volatile_range(&c_conn->property_info, \"sync_backlight_level\",\n"
     "\t\t\t\t0x0, 0, ~0, 0, CONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL);\n#endif\n"
     "#ifdef OPLUS_FEATURE_DISPLAY\n\t\tmsm_property_install_volatile_range(&c_conn->property_info, \"sync_backlight_level\",\n"),
    ("display-drivers/msm/sde/sde_connector.c",
     "#ifdef OPLUS_FEATURE_DISPLAY\n\tcase CONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL:\n"
     "\t\tmsm_property_set_dirty(&c_conn->property_info, &c_state->property_state, idx);\n",
     "#ifndef OPLUS_FEATURE_DISPLAY\t/* op13 (scripts/tp_op13_fix.py) */\n\tcase CONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL:\n"
     "\t\tmsm_property_set_dirty(&c_conn->property_info, &c_state->property_state, idx);\n\t\tbreak;\n#endif\n"
     "#ifdef OPLUS_FEATURE_DISPLAY\n\tcase CONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL:\n"
     "\t\tmsm_property_set_dirty(&c_conn->property_info, &c_state->property_state, idx);\n"),
    ("display-drivers/msm/sde/sde_connector.c",
     "\t\t\tbacklight_device_set_brightness(c_conn->bl_device, b_lvl);\n\t\t\tbreak;\n"
     "\t\tdefault:\n\t\t\t/* nothing to do for most properties */\n",
     "\t\t\tbacklight_device_set_brightness(c_conn->bl_device, b_lvl);\n\t\t\tbreak;\n"
     "#ifndef OPLUS_FEATURE_DISPLAY\n"
     "\t\tcase CONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL: {\t/* op13 (scripts/tp_op13_fix.py) */\n"
     "\t\t\textern u32 k618_panel_power_seq;\n"
     "\t\t\tstatic u32 k618_bl_applied, k618_seq_seen;\n"
     "\t\t\tstruct dsi_display *k618_disp = c_conn->connector_type == DRM_MODE_CONNECTOR_DSI ?\n"
     "\t\t\t\t\t\t\t c_conn->display : NULL;\n"
     "\t\t\tu32 k618_seq = READ_ONCE(k618_panel_power_seq);\n\n"
     "\t\t\tb_lvl = sde_connector_get_property(connector->state,\n"
     "\t\t\t\t\t\tCONNECTOR_PROP_SYNC_BACKLIGHT_LEVEL);\n"
     "\t\t\tif (!c_conn->bl_device || !k618_disp || !k618_disp->panel ||\n"
     "\t\t\t    !k618_disp->panel->panel_initialized)\n\t\t\t\tbreak;\n"
     "\t\t\tif (b_lvl != k618_bl_applied || k618_seq != k618_seq_seen) {\n"
     "\t\t\t\tbacklight_device_set_brightness(c_conn->bl_device, b_lvl);\n"
     "\t\t\t\tk618_bl_applied = b_lvl;\n\t\t\t\tk618_seq_seen = k618_seq;\n\t\t\t}\n"
     "\t\t\tbreak;\n\t\t}\n#endif\n"
     "\t\tdefault:\n\t\t\t/* nothing to do for most properties */\n"),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "int dsi_panel_set_lp1(struct dsi_panel *panel)\n{\n",
     "/* op13: panel power transitions, after which the composer's level is applied again\n"
     " * (sde_connector.c, scripts/tp_op13_fix.py) */\n"
     "u32 k618_panel_power_seq;\n\n"
     "int dsi_panel_set_lp1(struct dsi_panel *panel)\n{\n\tWRITE_ONCE(k618_panel_power_seq, k618_panel_power_seq + 1);\n"),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "int dsi_panel_set_lp2(struct dsi_panel *panel)\n{\n",
     "int dsi_panel_set_lp2(struct dsi_panel *panel)\n{\n\tWRITE_ONCE(k618_panel_power_seq, k618_panel_power_seq + 1);\n"),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "int dsi_panel_set_nolp(struct dsi_panel *panel)\n{\n",
     "int dsi_panel_set_nolp(struct dsi_panel *panel)\n{\n\tWRITE_ONCE(k618_panel_power_seq, k618_panel_power_seq + 1);\n"),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "int dsi_panel_enable(struct dsi_panel *panel)\n{\n",
     "int dsi_panel_enable(struct dsi_panel *panel)\n{\n\tWRITE_ONCE(k618_panel_power_seq, k618_panel_power_seq + 1);\n"),
    # AOD：在 LP1/LP2 模式下，面板的 0x51 寄存器控制 AOD 亮度——LP1 命令集末尾已下发 AOD "high" 档
    # （AA569 面板为 51 00 00 0c d4）。一加扩展在此状态从不写入常规亮度（oplus_ofp_backlight_filter：
    # "aod state is true, filter backlight"），而是按环境光选择 DT 的 aod-high/aod-low 命令集。
    # 未拦截时，息屏约 4 秒进入 LP1 后 composer 亮度被直接写入 0x51（test-58：AOD 异常过亮）。
    # 现改为在 LP1/LP2 下按亮度映射 DT 的 AOD 命令集：暗环境 AOD 选 low（低于最大亮度 1/8：test-58 中
    # ColorOS 暗环境请求 3.5 nit，其余为 126 nit），其余选 high；NOLP 亮屏后由上文 sde_connector.c 重新
    # 应用常规亮度。每次切换记录 "op13: AOD light" 日志以便校准阈值。
    # （锚定在表尾：参考仓 tp_fix.py 会在 FPS_SWITCH 后追加小米命令集）
    ("display-drivers/msm/dsi/dsi_defs.h",
     "\tDSI_CMD_SET_MAX\n};",
     "\tDSI_CMD_SET_K618_AOD_HIGH,\t/* op13: the DT's AOD light modes (scripts/tp_op13_fix.py) */\n"
     "\tDSI_CMD_SET_K618_AOD_LOW,\n"
     "\tDSI_CMD_SET_MAX\n};"),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "};\n\nconst char *cmd_set_state_map[DSI_CMD_SET_MAX] = {",
     "\t\"qcom,mdss-dsi-aod-high-mode-command\",\t/* op13 (scripts/tp_op13_fix.py) */\n"
     "\t\"qcom,mdss-dsi-aod-low-mode-command\",\n"
     "};\n\nconst char *cmd_set_state_map[DSI_CMD_SET_MAX] = {"),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "};\n#endif /* OPLUS_FEATURE_DISPLAY */\n\nint dsi_panel_get_cmd_pkt_count(",
     "\t\"qcom,mdss-dsi-aod-high-mode-command-state\",\t/* op13 (scripts/tp_op13_fix.py) */\n"
     "\t\"qcom,mdss-dsi-aod-low-mode-command-state\",\n"
     "};\n#endif /* OPLUS_FEATURE_DISPLAY */\n\nint dsi_panel_get_cmd_pkt_count("),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "int dsi_panel_set_backlight(struct dsi_panel *panel, u32 bl_lvl)\n{\n\tint rc = 0;\n"
     "\tstruct dsi_backlight_config *bl = &panel->bl_config;\n\n"
     "\tif (panel->host_config.ext_bridge_mode)\n\t\treturn 0;\n",
     "/* op13: the AOD light mode sent last in this LP1/LP2 stay, -1 none (LP1 sends its own) */\n"
     "static int k618_aod_light = -1;\n\n"
     "int dsi_panel_set_backlight(struct dsi_panel *panel, u32 bl_lvl)\n{\n\tint rc = 0;\n"
     "\tstruct dsi_backlight_config *bl = &panel->bl_config;\n\n"
     "\tif (panel->host_config.ext_bridge_mode)\n\t\treturn 0;\n\n"
     "\t/* op13: in AOD the level picks the panel's AOD light mode, it is not written as is\n"
     "\t * (scripts/tp_op13_fix.py) */\n"
     "\tif (panel->power_mode == SDE_MODE_DPMS_LP1 || panel->power_mode == SDE_MODE_DPMS_LP2) {\n"
     "\t\tint light = bl_lvl < max(bl->bl_max_level / 8, 1U) ?\n"
     "\t\t\t\tDSI_CMD_SET_K618_AOD_LOW : DSI_CMD_SET_K618_AOD_HIGH;\n\n"
     "\t\tif (!bl_lvl || light == k618_aod_light || !panel->cur_mode ||\n"
     "\t\t    !panel->cur_mode->priv_info ||\n"
     "\t\t    !panel->cur_mode->priv_info->cmd_sets[light].count)\n\t\t\treturn 0;\n"
     "\t\trc = dsi_panel_tx_cmd_set(panel, light, false);\n"
     "\t\tif (!rc)\n\t\t\tk618_aod_light = light;\n"
     "\t\tDSI_INFO(\"op13: AOD light %s (level %u), rc=%d\\n\",\n"
     "\t\t\t light == DSI_CMD_SET_K618_AOD_LOW ? \"low\" : \"high\", bl_lvl, rc);\n"
     "\t\treturn rc;\n\t}\n"
     "\tk618_aod_light = -1;\n"),
    ("display-drivers/msm/dsi/dsi_panel.c",
     "int dsi_panel_set_lp1(struct dsi_panel *panel)\n{\n\tWRITE_ONCE(k618_panel_power_seq, k618_panel_power_seq + 1);\n",
     "int dsi_panel_set_lp1(struct dsi_panel *panel)\n{\n\tWRITE_ONCE(k618_panel_power_seq, k618_panel_power_seq + 1);\n"
     "\tk618_aod_light = -1;\t/* op13: LP1's own commands set the AOD level */\n"),
    # sun_perf_gpuconf 启用了 KGSL_USE_SHMEM：自 6.12.18 起 android_rvh_shmem_get_folio 传入 folio order，
    # 6.18 同样适用，并非只到 6.13
    ("graphics-kernel/kgsl_sharedmem.c",
     "#if ((KERNEL_VERSION(6, 12, 18) <= LINUX_VERSION_CODE) && \\\n"
     "\t(KERNEL_VERSION(6, 13, 0) > LINUX_VERSION_CODE))\n"
     "static void kgsl_shmem_fill_page(",
     "#if (KERNEL_VERSION(6, 12, 18) <= LINUX_VERSION_CODE)\n"
     "static void kgsl_shmem_fill_page("),
    # display_modules.bzl 在 HDMI 源文件中列出了 msm/hdmi/hdmi_power.c 和 hdmi_parser.c（sun 配置开启了
    # HDMI），但 Kbuild 遗漏了它们（modpost 报 hdmi_power_put、hdmi_parser_put 未定义）。其余缺失的
    # .bzl 源文件均受 sun 未开启的选项控制。
    ("display-drivers/msm/Kbuild",
     "\t\t\t\thdmi/hdmi_pll_snps.o \\\n",
     "\t\t\t\thdmi/hdmi_pll_snps.o \\\n\t\t\t\thdmi/hdmi_power.o \\\n\t\t\t\thdmi/hdmi_parser.o \\\n"),
    # OnePlus 13 的 composer（6.6 时代，一加 SM8750 sde_drm.h）传入的 sde_drm_scaler_v2 不含 6.12 新增的
    # 8 个尾部字段（edge_bleed_sup_en .. halo_suppress_coeff）：仅拷贝其实际发送部分，其余置零（关闭），
    # 避免越界读取用户空间后续 32 字节脏内存
    ("display-drivers/msm/sde/sde_plane.c",
     "\tif (copy_from_user(&scale_v2, usr, sizeof(scale_v2))) {\n",
     "\t/* op13: the 6.6 composer's sde_drm_scaler_v2 ends before edge_bleed_sup_en */\n"
     "\tmemset(&scale_v2, 0, sizeof(scale_v2));\n"
     "\tif (copy_from_user(&scale_v2, usr, offsetof(struct sde_drm_scaler_v2, edge_bleed_sup_en))) {\n"),
    ("display-drivers/msm/sde/sde_crtc.c",
     "\t\t\tif (copy_from_user(&scaler_v2, scaler_v2_usr,\n"
     "\t\t\t\t\tsizeof(scaler_v2))) {\n",
     "\t\t\t/* op13: the 6.6 composer's sde_drm_scaler_v2 ends before edge_bleed_sup_en */\n"
     "\t\t\tmemset(&scaler_v2, 0, sizeof(scaler_v2));\n"
     "\t\t\tif (copy_from_user(&scaler_v2, scaler_v2_usr,\n"
     "\t\t\t\t\toffsetof(struct sde_drm_scaler_v2, edge_bleed_sup_en))) {\n"),
    # 按 OnePlus 13 GMU 固件格式调整 H2F_MSG_CONTEXT_POINTERS：SM8850 在末尾追加了 dcvs_profile_addr
    # （GMU DCVS 配置，sun GPU 不用），SM8750 止于 gmu_context_queue_addr。test-43 中 surfaceflinger 创建
    # 首个 GPU 上下文即返回 "HFI Error Received: 8 1345 HandleHfiCommand"，随后 GMU 故障并触发 snapshot。
    # 此外 OnePlus 13 的 composer 以 0x80000014 请求触控按下事件（见其 sde_drm.h）；SM8850 将该号给了
    # VM_RECLAIM 并将 TP_TOUCHDOWN 移至 0x80000015（test-43："failed to enable event 80000014"）。恢复为
    # OnePlus 13 编号。
    ("display-drivers/include/uapi/display/drm/sde_drm.h",
     "#define DRM_EVENT_VM_RECLAIM 0X80000014\n#ifdef OPLUS_FEATURE_DISPLAY\n"
     "#define DRM_EVENT_TP_TOUCHDOWN 0x80000015 /* tp touch down event */\n",
     "#define DRM_EVENT_VM_RECLAIM 0X80000015\t/* op13: TP_TOUCHDOWN's number in the 6.6 user space */\n"
     "#ifdef OPLUS_FEATURE_DISPLAY\n#define DRM_EVENT_TP_TOUCHDOWN 0x80000014 /* tp touch down event */\n"),
    # 6.6 composer 下发的色彩处理 blob 比 SM8850 结构体更短：demura 配置缺少 cfg0_param_7/8（短 8 字节），
    # dither 配置缺少扩展矩阵（短 1028 字节）。改为零填充后接收（新字段 0 即默认值）而非直接拒绝。
    # test-43："invalid blob len 8560 exp 8568 feature 38"。
    ("display-drivers/msm/sde/sde_color_processing.c",
     "\tif (blob->length != prop_node->prop_blob_sz) {\n"
     "\t\tDRM_ERROR(\"invalid blob len %zd exp %d feature %d\\n\",\n"
     "\t\t    blob->length, prop_node->prop_blob_sz, prop_node->feature);\n",
     "\t/* op13: the 6.6 composer's shorter demura (-8) and dither (-1028) configs, zero-padded */\n"
     "\tif (blob->length < prop_node->prop_blob_sz &&\n"
     "\t    (prop_node->prop_blob_sz - blob->length == 8 ||\n"
     "\t     prop_node->prop_blob_sz - blob->length == 1028)) {\n"
     "\t\tstruct drm_property_blob *nb = drm_property_create_blob(crtc->dev,\n"
     "\t\t\t\t\tprop_node->prop_blob_sz, NULL);\n\n"
     "\t\tif (!IS_ERR(nb)) {\n"
     "\t\t\tmemcpy(nb->data, blob->data, blob->length);\n"
     "\t\t\tdrm_property_blob_put(blob);\n"
     "\t\t\tblob = nb;\n"
     "\t\t}\n"
     "\t}\n"
     "\tif (blob->length != prop_node->prop_blob_sz) {\n"
     "\t\tDRM_ERROR(\"invalid blob len %zd exp %d feature %d\\n\",\n"
     "\t\t    blob->length, prop_node->prop_blob_sz, prop_node->feature);\n"),
    # gpu_as_op13() 移除了 CLX 表（手机 GMU 固件会在其上卡死）但保留了 CLX 特性位，导致 KGSL 每次开机
    # 在关闭 CLX 前先触发 WARN（adreno_gen8_hfi.c:658，test-70）。保持同样结果但去掉告警。
    # 另自 6.13 起 kthread_create_worker() 不再自动启动线程（scripts/vendor_fix618.py 对其它驱动有同类规则）：
    # KGSL 的 devfreq-notify 与 cooling worker 原本在首次入队前一直处于未启动的不可中断睡眠，每 2 分钟触发
    # 一次 hung 告警（test-70）
    ("graphics-kernel/kgsl_pwrscale.c",
     'kthread_create_worker(0, "kgsl_devfreq_notifier");',
     'kthread_run_worker(0, "kgsl_devfreq_notifier");\t/* op13: 6.13+ */'),
    ("graphics-kernel/kgsl_pwrctrl.c",
     'kthread_create_worker(0, "kgsl_cooling_worker");',
     'kthread_run_worker(0, "kgsl_cooling_worker");\t/* op13: 6.13+ */'),
    ("graphics-kernel/adreno_gen8_hfi.c",
     "\tif (WARN_ON(!gen8_core->clx_tbl)) {\n",
     "\tif (!gen8_core->clx_tbl) {\t/* op13: no CLX table (scripts/tp_op13_fix.py) */\n"),
    ("graphics-kernel/adreno_hfi.h",
     "\tu32 gmu_context_queue_addr;\n\tu32 dcvs_profile_addr;\n} __packed;",
     "\tu32 gmu_context_queue_addr;\n\t/* op13: no dcvs_profile_addr (SM8750 GMU firmware) */\n} __packed;"),
    ("graphics-kernel/adreno_gen8_hwsched_hfi.c",
     "\tcmd.version = 1;\n\tcmd.dcvs_profile_addr = GMU_BUF_ADDR(md);\n",
     "\t/* op13: version 0 and no dcvs_profile_addr, as the OnePlus 13's own KGSL sends it: version 1\n"
     "\t * announces the SM8850 layout with dcvs_profile_addr, which its GMU firmware does not have */\n"
     "\t(void)md;\n"),
]


def gpu_as_op13(root):
    """按 OnePlus 13 自带 KGSL 的方式配置其 GPU（Adreno 830：Sun v2 DT 对应 gen8_0_1，v1 对应 gen8_0_0）：
    去除 SM8850 发给 GMU 的热缓解（GMU thermal mitigation）、热配置（therm_profile）和无容错超时
    （cl_no_ft_timeout_ms，一加在 SM8750 上已按 "bug:8274887" 去掉），同时去掉 CLX 表：一加 SM8750 KGSL
    虽在代码中构造同名表，但此处 GMU 固件每次开机均回复错误 115（test-40 与 test-44 发送后卡死；test-43
    移除后 GPU 正常拉起）。test-40 中 GMU 固件在启动握手返回 HFI error 115（ResMgrCalibrate）后停止应答，
    GPU 无法拉起，surfaceflinger 持续崩溃。"""
    path = os.path.join(root, "graphics-kernel/adreno-gpulist.h")
    if not os.path.exists(path):
        return 0
    text = open(path, encoding="utf-8", errors="surrogateescape").read()
    n = 0

    def fix(m):
        nonlocal n
        b = m.group(0)
        b2 = b.replace("ADRENO_ACD | ADRENO_CLX | ADRENO_GMU_THERMAL_MITIGATION,", "ADRENO_ACD | ADRENO_CLX,")
        b2 = re.sub(r"\n\t\.(cl_no_ft_timeout_ms|therm_profile|clx_tbl) =[^\n]*,", "", b2)
        if b2 != b:
            n += 1
        return b2
    text = re.sub(r"static const struct adreno_gen8_core adreno_gpu_core_gen8_0_[01] = \{.*?\n\};", fix, text,
                  flags=re.S)
    if n:
        open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text)
    return n


def main(argv):
    root = argv[1]
    n = gpu_as_op13(root)
    for rel, old, new in EDITS:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            continue
        text = open(path, encoding="utf-8", errors="surrogateescape").read()
        if new in text:
            continue
        if old in text:
            open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text.replace(old, new))
            n += 1
        else:
            print(f"tp_op13_fix: {rel}: text to change not found", file=sys.stderr)
            return 1
    print(f"tp_op13_fix: {n} changes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
