op13_overrides_config = {
    # Qualcomm's TZ memory allocator mode (the kernel's choice, not in gki_defconfig), as the reference
    "CONFIG_QCOM_TZMEM_MODE_SHMBRIDGE": "y",
    # WALT is written against 6.12's scheduler internals: off until it is ported (as the reference)
    "CONFIG_SCHED_WALT": "n",
    # the OnePlus 13 loads qcom-cpufreq-hw in its first stage (sun_perf.bzl leaves it out)
    "CONFIG_ARM_QCOM_CPUFREQ_HW": "m",
    # OnePlus' additions to minidump_log.c use the dynamic stack registration's definitions; canoe
    # (what the reference builds) has it on, sun_perf.bzl off -- and 92 modules need minidump
    "CONFIG_QCOM_DYN_MINIDUMP_STACK": "y",
    # OnePlus' power statistics hooks in the SoC drivers (qcom_stats, smp2p, clk-debug,
    # debug-regulator), as OnePlus' canoe_perf.bzl has them: the OnePlus 13 loads oplus_rpmh_statics
    # and oplus_standby_netlink, which link against what these export (get_drvdata,
    # get_oplus_smp2p_state_list, get_suspend_clk_list, get_suspend_regulator_list)
    "CONFIG_OPLUS_RPMH_QCOM": "y",
    "CONFIG_OPLUS_POWERINFO_STANDBY_DEBUG": "y",
    "CONFIG_OPLUS_FEATURE_STANDBY_NETLINK_CLOCK": "y",
    "CONFIG_OPLUS_FEATURE_STANDBY_NETLINK_REGULATOR": "y",
    "CONFIG_OPLUS_FEATURE_STANDBY_NETLINK_SMP2P": "y",
    # GEAS (OnePlus' frame-driven DDR/LLCC voting) hooks in the SoC's bwmon and memlat, as OnePlus'
    # canoe_perf.bzl has them and its Bazel builds always pass them to those two (dcvs/modules.bzl's
    # copts, which the reference's Kbuild drops as OnePlus-only): bwmon exports
    # init_geas_with_bwmon and memlat geas_update_memlat_params, which oplus_bsp_geas_system links
    # against. bwmon's struct hwmon_node then has GEAS' part, as GEAS sees it (it reads bwmon.h
    # with the same option on, device/op13/oplus-features.config); its header
    # <linux/bwmon_geas.h> is linked in by scripts/build_soc.sh
    "CONFIG_OPLUS_FEATURE_GEAS": "m",
    "CONFIG_OPLUS_FEATURE_GEAS_FDRIVE": "m",
    "CONFIG_OPLUS_FEATURE_GEAS_MEMLAT": "m",
    # Allow normal reboots on SM8750: qcom-dload-mode clears Qualcomm's DLOAD/SDI cookie via SCM
    # at probe (with DEFAULT=n) and on clean reboot (QCOM_DOWNLOAD_NODUMP). Without it, PSCI reset
    # drops into 05c6:900e crashdump black screen.
    "CONFIG_POWER_RESET_QCOM_DOWNLOAD_MODE": "m",
    "CONFIG_POWER_RESET_QCOM_DOWNLOAD_MODE_DEFAULT": "n",
    # NOT CONFIG_MSM_TMECOM_QMP: that tmecom-intf is the reference's copy of Xiaomi's 5.15 one, for
    # its SM8550 ICE step (off on sun, scripts/soc_fix.py). On, it also reaches the techpacks'
    # configuration, where tz_log then wants tmelog_process_request, which only securemsm's own
    # tmecom has: securemsm and with it msm_drm failed to link (test-26 had neither)
}
