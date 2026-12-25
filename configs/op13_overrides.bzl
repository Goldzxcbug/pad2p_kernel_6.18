op13_overrides_config = {
    # 高通 TZ 内存分配器模式（gki_defconfig 未显式指定，与参考移植保持一致）
    "CONFIG_QCOM_TZMEM_MODE_SHMBRIDGE": "y",
    # SoC 树内 WALT 基于 6.12 调度内部接口，先在 SoC 构建中关闭，后续由 build_walt.sh 独立编译
    "CONFIG_SCHED_WALT": "n",
    # 第一阶段需加载 qcom-cpufreq-hw（sun_perf.bzl 默认未包含）
    "CONFIG_ARM_QCOM_CPUFREQ_HW": "m",
    # 一加对 minidump_log.c 的改动依赖动态栈注册定义（92 个模块依赖 minidump）
    "CONFIG_QCOM_DYN_MINIDUMP_STACK": "y",
    # 一加待机功耗统计钩子（qcom_stats、smp2p、clk-debug、debug-regulator），
    # 供 oplus_rpmh_statics 与 oplus_standby_netlink 链接所需导出符号
    "CONFIG_OPLUS_RPMH_QCOM": "y",
    "CONFIG_OPLUS_POWERINFO_STANDBY_DEBUG": "y",
    "CONFIG_OPLUS_FEATURE_STANDBY_NETLINK_CLOCK": "y",
    "CONFIG_OPLUS_FEATURE_STANDBY_NETLINK_REGULATOR": "y",
    "CONFIG_OPLUS_FEATURE_STANDBY_NETLINK_SMP2P": "y",
    # GEAS（一加帧驱动 DDR/LLCC 投票）在 SoC bwmon/memlat 中的钩子，
    # 导出 init_geas_with_bwmon 与 geas_update_memlat_params 供 oplus_bsp_geas_system 链接
    "CONFIG_OPLUS_FEATURE_GEAS": "m",
    "CONFIG_OPLUS_FEATURE_GEAS_FDRIVE": "m",
    "CONFIG_OPLUS_FEATURE_GEAS_MEMLAT": "m",
    # 不启用 CONFIG_MSM_TMECOM_QMP：会引入与 securemsm/tz_log 冲突的 tmelog_process_request 依赖，
    # 导致 securemsm 与 msm_drm 链接失败
}
