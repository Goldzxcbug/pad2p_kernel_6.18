#!/usr/bin/env python3
"""vendor_fix.py [--if-present] [--only <text>] <tree>：一加驱动源码中非 6.6 -> 6.18 API 变更类的修复
——包括 6.18 上的运行时告警与日志刷屏治理。具备幂等性。源自 walunt236/op13_kernel_6.18
（opt/vendor_fix.py：a5eca7a、295bf77、fc17264、b4c1b2e、b9e8508、e408d28）。

scripts/build_vendor.sh 在 prepare 之后（即 oplus_fix.py 和 6.18 通用替换之后）对 OnePlus 13 源码树
运行本脚本；scripts/build_display.sh 直接从该树复制显示驱动，因此显示修复也一并生效。
scripts/build_extra.sh（触控）对每个复制出来的目录附带 --if-present 运行，仅修复存在的文件。
对于 OnePlus 15 源码树（仅构建其中少数驱动，含 Wi-Fi），build_vendor.sh 使用 --only qcacld 仅应用
Wi-Fi 修复。每项修复必须在所匹配的每个文件中恰好找到一次锚点，否则中止构建；未传 --if-present 时，
匹配不到任何文件的修复项同样中止构建。
"""
import os
import pathlib
import sys

args = sys.argv[1:]
IF_PRESENT = False
ONLY = None	# --only <text>：仅执行文件路径模式包含该子串的修复项
while args and args[0].startswith("--"):
    if args[0] == "--if-present":
        IF_PRESENT = True
        args = args[1:]
    elif args[0] == "--only":
        ONLY = args[1]
        args = args[2:]
    else:
        sys.exit(f"vendor_fix: unknown option {args[0]}")
T = os.path.abspath(args[0])

# (源码树内文件 glob, 旧文本, 新文本, 已修复标记)。glob 会命中所有副本：prepare 已将源码树中的
# 目录软链展开为真实目录副本（如 charger/bazel/v2 -> ../v2），Bazel 定义实际编译的是副本，
# 因此每个副本都需修复，且各自锚点恰好出现一次
FIXES = [
    # 多总线智能功放布局（如 OPD2413 在 i2c-4 和 i2c-9 上同时挂有 0x34/0x35/0x36 的 AW882XX）若仅以
    # 7 位 I2C 地址命名 proc 节点会发生冲突，触发 proc_register() WARNING。现加入 I2C 适配器编号
    # （仍匹配 SELinux 的 genfscon "/audio_pa_i2c_aging/pa_.*"），并加锁保护并发 probe 下的 proc_mkdir()。
    (
        "vendor/oplus/kernel/audio/codecs/aw882xx/aw882xx.c",
        'static struct proc_dir_entry *fpga_audio_pa_proc_dir = NULL;\n'
        'static int aw882xx_proc_init(struct aw882xx *aw882xx)\n'
        '{\n'
        '\tconst char *proc_path = "audio_pa_i2c_aging";\n'
        '\tchar pa_name[10] = {0};\n'
        '\n'
        '\taw_pr_info("%s: enter", __func__);\n'
        '\n'
        '\tif (fpga_audio_pa_proc_dir == NULL) {\n'
        '\t\tfpga_audio_pa_proc_dir = proc_mkdir(proc_path, NULL);\n'
        '\t}\n'
        '\n'
        '\tsnprintf(pa_name, 10, "pa_0x%x", aw882xx->i2c->addr);\n'
        '\taw_pr_info("%s: pa_name=%s", __func__, pa_name);\n'
        '\tproc_create_data((const char*)pa_name, S_IRUGO, fpga_audio_pa_proc_dir,\n'
        '\t\t\t\t&aw882xx_i2c_test_fops, aw882xx->i2c);\n'
        '\n'
        '\treturn 0;\n'
        '}\n',
        'static DEFINE_MUTEX(fpga_audio_pa_proc_lock);\n'
        'static struct proc_dir_entry *fpga_audio_pa_proc_dir = NULL;\n'
        'static int aw882xx_proc_init(struct aw882xx *aw882xx)\n'
        '{\n'
        '\tconst char *proc_path = "audio_pa_i2c_aging";\n'
        '\tchar pa_name[24] = {0};\n'
        '\n'
        '\taw_pr_info("%s: enter", __func__);\n'
        '\n'
        '\tmutex_lock(&fpga_audio_pa_proc_lock);\n'
        '\tif (fpga_audio_pa_proc_dir == NULL)\n'
        '\t\tfpga_audio_pa_proc_dir = proc_mkdir(proc_path, NULL);\n'
        '\tmutex_unlock(&fpga_audio_pa_proc_lock);\n'
        '\tif (!fpga_audio_pa_proc_dir)\n'
        '\t\treturn -ENOMEM;\n'
        '\n'
        '\tsnprintf(pa_name, sizeof(pa_name), "pa_%d_0x%x",\n'
        '\t\t aw882xx->i2c->adapter->nr, aw882xx->i2c->addr);\n'
        '\taw_pr_info("%s: pa_name=%s", __func__, pa_name);\n'
        '\tproc_create_data((const char *)pa_name, S_IRUGO, fpga_audio_pa_proc_dir,\n'
        '\t\t\t\t&aw882xx_i2c_test_fops, aw882xx->i2c);\n'
        '\n'
        '\treturn 0;\n'
        '}\n',
        'fpga_audio_pa_proc_lock',
    ),
    # Linux 6.18 的 kernel_read() 要求实现 proc_read_iter（seq_read_iter）；仅实现 .proc_read 会报
    # "kernel read not supported for file /game_opt/game_pid"。将 game_pid 改为 single_open + seq_read_iter，
    # 兼顾用户态 cat 与内核态 HMBird II 自动附着读取。
    (
        "vendor/oplus/kernel/cpu/game_opt/task_util.c",
        'static ssize_t game_pid_proc_read(struct file *file, char __user *buf, size_t count, loff_t *ppos)\n'
        '{\n'
        '\tchar page[128] = {0};\n'
        '\tint len;\n'
        '\n'
        '\traw_spin_lock(&g_lock);\n'
        '\tlen = snprintf(page, sizeof(page), "game_pid=%d child_num=%d ui_assist_num=%d\\n",\n'
        '\t\tgame_pid, child_num, ui_assist_num);\n'
        '\traw_spin_unlock(&g_lock);\n'
        '\n'
        '\treturn simple_read_from_buffer(buf, count, ppos, page, len);\n'
        '}\n'
        '\n'
        'static const struct proc_ops game_pid_proc_ops = {\n'
        '\t.proc_write\t\t= game_pid_proc_write,\n'
        '\t.proc_read\t\t= game_pid_proc_read,\n'
        '\t.proc_lseek\t\t= default_llseek,\n'
        '};\n',
        'static int game_pid_proc_show(struct seq_file *m, void *v)\n'
        '{\n'
        '\tpid_t gp;\n'
        '\tint cn, uan;\n'
        '\n'
        '\traw_spin_lock(&g_lock);\n'
        '\tgp = game_pid;\n'
        '\tcn = child_num;\n'
        '\tuan = ui_assist_num;\n'
        '\traw_spin_unlock(&g_lock);\n'
        '\n'
        '\tseq_printf(m, "game_pid=%d child_num=%d ui_assist_num=%d\\n", gp, cn, uan);\n'
        '\treturn 0;\n'
        '}\n'
        '\n'
        'static int game_pid_proc_open(struct inode *inode, struct file *file)\n'
        '{\n'
        '\treturn single_open(file, game_pid_proc_show, NULL);\n'
        '}\n'
        '\n'
        'static const struct proc_ops game_pid_proc_ops = {\n'
        '\t.proc_open\t\t= game_pid_proc_open,\n'
        '\t.proc_write\t\t= game_pid_proc_write,\n'
        '\t.proc_read\t\t= seq_read,\n'
        '\t.proc_read_iter\t\t= seq_read_iter,\n'
        '\t.proc_lseek\t\t= seq_lseek,\n'
        '\t.proc_release\t\t= single_release,\n'
        '};\n',
        'game_pid_proc_show',
    ),
    (
        "vendor/oplus/kernel/audio/codecs/tfa98xx-v6/tfa98xx_v6.c",
        'static struct proc_dir_entry *fpga_audio_pa_proc_dir = NULL;\n'
        'static int tfa98xx_proc_init(struct tfa98xx *tfa98xx)\n'
        '{\n'
        '\tconst char *proc_path = "audio_pa_i2c_aging";\n'
        '\tchar pa_name[10] = {0};\n'
        '\n'
        '\tpr_info("%s: enter\\n", __func__);\n'
        '\n'
        '\tif (fpga_audio_pa_proc_dir == NULL) {\n'
        '\t\tfpga_audio_pa_proc_dir = proc_mkdir(proc_path, NULL);\n'
        '\t}\n'
        '\n'
        '\tsnprintf(pa_name, 10, "pa_0x%x", tfa98xx->i2c->addr);\n'
        '\tpr_info("%s: pa_name=%s\\n", __func__, pa_name);\n'
        '\tproc_create_data((const char*)pa_name, S_IRUGO, fpga_audio_pa_proc_dir,\n'
        '\t\t\t\t&tfa98xx_i2c_test_fops, tfa98xx->i2c);\n'
        '\n'
        '\treturn 0;\n'
        '}\n',
        'static DEFINE_MUTEX(fpga_audio_pa_proc_lock);\n'
        'static struct proc_dir_entry *fpga_audio_pa_proc_dir = NULL;\n'
        'static int tfa98xx_proc_init(struct tfa98xx *tfa98xx)\n'
        '{\n'
        '\tconst char *proc_path = "audio_pa_i2c_aging";\n'
        '\tchar pa_name[24] = {0};\n'
        '\n'
        '\tpr_info("%s: enter\\n", __func__);\n'
        '\n'
        '\tmutex_lock(&fpga_audio_pa_proc_lock);\n'
        '\tif (fpga_audio_pa_proc_dir == NULL)\n'
        '\t\tfpga_audio_pa_proc_dir = proc_mkdir(proc_path, NULL);\n'
        '\tmutex_unlock(&fpga_audio_pa_proc_lock);\n'
        '\tif (!fpga_audio_pa_proc_dir)\n'
        '\t\treturn -ENOMEM;\n'
        '\n'
        '\tsnprintf(pa_name, sizeof(pa_name), "pa_%d_0x%x",\n'
        '\t\t tfa98xx->i2c->adapter->nr, tfa98xx->i2c->addr);\n'
        '\tpr_info("%s: pa_name=%s\\n", __func__, pa_name);\n'
        '\tproc_create_data((const char *)pa_name, S_IRUGO, fpga_audio_pa_proc_dir,\n'
        '\t\t\t\t&tfa98xx_i2c_test_fops, tfa98xx->i2c);\n'
        '\n'
        '\treturn 0;\n'
        '}\n',
        'fpga_audio_pa_proc_lock',
    ),
    # 未插电时 UFCS 策略引擎会在两次握手间无限期休眠。
    # TASK_IDLE 仍可被 wake_up() 唤醒，且需允许 kthread_stop 退出等待。
    (
        "vendor/oplus/kernel/charger/**/v2/ufcs/ufcs_policy_engine.c",
        "\t\twait_event(class->sm_wq, class->sm_task_wakeup);\n"
        "\t\tclass->sm_task_wakeup = false;\n",
        "\t\twait_event_idle(class->sm_wq, kthread_should_stop() ||\n"
        "\t\t\t\tREAD_ONCE(class->sm_task_wakeup));\n"
        "\t\tif (kthread_should_stop())\n"
        "\t\t\tbreak;\n"
        "\t\tWRITE_ONCE(class->sm_task_wakeup, false);\n",
        "wait_event_idle(class->sm_wq, kthread_should_stop() ||",
    ),
    *[
        (
            "vendor/oplus/kernel/charger/**/v2/ufcs/ufcs_intf.c",
            f"\tclass->sm_task_wakeup = {value};\n",
            f"\tWRITE_ONCE(class->sm_task_wakeup, {value});\n",
            f"WRITE_ONCE(class->sm_task_wakeup, {value});",
        )
        for value in ("true", "false")
    ],
    # 成功读到 0 循环次数是合法值。保留厂商在双电量计电池包中对缺失电芯的处理，同时单独报告真正错误。
    (
        "vendor/oplus/kernel/charger/**/v2/mms/oplus_mms_gauge.c",
        '\tif ((rc < 0) || (main_cc <= 0)) {\n'
        '\t\tchg_err("get battery cc error, rc=%d\\n", rc);\n',
        '\tif (rc < 0 || main_cc < 0) {\n'
        '\t\tchg_err("get battery cc error, rc=%d cc=%d\\n", rc, main_cc);\n',
        'if (rc < 0 || main_cc < 0)',
    ),
    (
        "vendor/oplus/kernel/charger/**/v2/mms/oplus_mms_gauge.c",
        '\t\tif ((rc < 0) || (sub_cc <= 0)) {\n'
        '\t\t\tchg_err("get sub battery cc error, rc=%d\\n", rc);\n',
        '\t\tif (rc < 0 || sub_cc < 0)\n'
        '\t\t\tchg_err("get sub battery cc error, rc=%d cc=%d\\n", rc, sub_cc);\n'
        '\t\tif (rc < 0 || sub_cc <= 0) {\n',
        'if (rc < 0 || sub_cc < 0)',
    ),
    # 充电 plc 驱动在 probe 时通过 proc_mkdir("charger/plc", NULL) 创建 /proc/charger/plc，而
    # /proc/charger 归属 oplus_chg_comm.c。6.18 上 plc 先于后者 probe，__xlate_proc_name 触发
    # "name 'charger/plc'" 告警且目录本来就建不成。现检查 /proc/charger 尚不存在时只打印一行日志并跳过创建
    # （各协议的 proc 初始化会跳过 NULL plc_entry）；实际也无使用者依赖它们
    (
        "vendor/oplus/kernel/charger/**/oplus_chg_plc.c",
        '\tchip->plc_entry = proc_mkdir("charger/plc", NULL);\n',
        "\t{\t/* op13: /proc/charger first (scripts/vendor_fix.py) */\n"
        "\t\tstruct path op13_charger;\n"
        "\n"
        '\t\tif (kern_path("/proc/charger", LOOKUP_DIRECTORY, &op13_charger)) {\n'
        '\t\t\tchg_info("/proc/charger not created yet: no charger/plc proc entries\\n");\n'
        "\t\t\tchip->plc_entry = NULL;\n"
        "\t\t} else {\n"
        "\t\t\tpath_put(&op13_charger);\n"
        '\t\t\tchip->plc_entry = proc_mkdir("charger/plc", NULL);\n'
        "\t\t}\n"
        "\t}\n",
        "op13: /proc/charger first",
    ),
    (
        "vendor/oplus/kernel/charger/**/oplus_chg_plc.c",
        "#include <linux/proc_fs.h>\n",
        "#include <linux/proc_fs.h>\n#include <linux/namei.h>\t/* op13: kern_path (scripts/vendor_fix.py) */\n",
        "op13: kern_path",
    ),

    # Wi-Fi：本树构建的 cnss2 通过 struct cnss_wlan_driver.update_status 回调 OnePlus 15 树构建的
    # qca_cld3_peach_v2（见 check_op15_fallback.sh）。两棵树的 cnss2.h 第二参数类型不同：本树为 uint32_t，
    # OnePlus 15 树为 enum cnss_driver_status（qcacld 的 pld_pcie_uevent() 按此编写）。虽 ABI 等价，
    # 但 kCFI 会对函数原型哈希（本侧 0x88c0ad96，目标侧 0xba009050），导致调用触发陷阱并 panic：
    # "CFI failure at cnss_pci_update_status ... (target: pld_pcie_uevent ...)" —— 每次重启
    # （cnss_reboot_notifier 在 init 关机后发送 CNSS_FW_DOWN）或 Wi-Fi 固件恢复（CNSS_RECOVERY）均会崩溃。
    # 因 enum 的兼容类型为 unsigned int，C 编译器不会告警。此处将本树头文件及本树 qcacld（pass 1 会先尝试
    # 构建本树版本）统一为 OnePlus 15 的原型，确保无论构建哪一版 qcacld，两侧 kCFI 哈希一致
    (
        "vendor/qcom/opensource/wlan/platform/inc/cnss2.h",
        "\tvoid (*update_status)(struct pci_dev *pdev, uint32_t status);\n",
        "\tvoid (*update_status)(struct pci_dev *pdev,\t/* op13: qcacld's prototype, for kCFI (scripts/vendor_fix.py) */\n"
        "\t\t\t      enum cnss_driver_status status);\n",
        "op13: qcacld's prototype, for kCFI",
    ),
    # （标记即 enum 参数本身：--only qcacld 也会匹配到的 OnePlus 15 树副本已具备该原型，会被自动跳过）
    (
        "vendor/qcom/opensource/wlan/qcacld-3.0/core/pld/src/pld_pcie.c",
        "static void pld_pcie_uevent(struct pci_dev *pdev, uint32_t status)\n",
        "static void pld_pcie_uevent(struct pci_dev *pdev,\t/* op13: cnss2.h's prototype, for kCFI (scripts/vendor_fix.py) */\n"
        "\t\t\t    enum cnss_driver_status status)\n",
        "enum cnss_driver_status status)",
    ),

    # 显示：sde_crtc 每次启用 CRTC 都会调用 drm_crtc_set_max_vblank_count(crtc, INT_MAX)。
    # DRM 要求在 vblank 关闭（inmodeset）时调用；部分亮屏路径未先关闭 vblank，导致亮屏触发 drm_vblank.c
    # 警告（带完整调用栈与模块列表）。该值恒为 INT_MAX 且无他处修改：仅首次设置即可达到相同状态且无警告
    (
        "vendor/qcom/opensource/display-drivers/msm/sde/sde_crtc.c",
        "\t\t\t\tdrm_crtc_set_max_vblank_count(crtc, INT_MAX);\n",
        "\t\t\t\tif (drm_crtc_vblank_crtc(crtc)->max_vblank_count != INT_MAX)"
        "\t/* op13: set once (scripts/vendor_fix.py) */\n"
        "\t\t\t\t\tdrm_crtc_set_max_vblank_count(crtc, INT_MAX);\n",
        "op13: set once (scripts/vendor_fix.py)",
    ),

    # ---- 日志刷屏治理：将按事件或每秒输出的 info 级日志限流为每调用点每分钟最多 3 条，其余静默丢弃
    # （不输出 "callbacks suppressed"）。偶发日志（状态变化、probe 结果）不受影响；不改动 error/warning 级别。
    # 6.18 开机 18 分钟 dmesg 排行：oplus_btuart_ux 7187 行、充电 chg_info 约 5000 行及 oplus_charge_info
    # 约 1000 行、eSIM GPIO ioctl 跟踪约 1600 行。
    # 充电 v2 的 chg_info 在默认日志级别下按调用点限流；若将 oplus_log_level 调高至 ALL_ERR 仍全量输出
    (
        "vendor/oplus/kernel/charger/**/v2/include/oplus_chg.h",
        "extern int oplus_log_level;\n",
        "extern int oplus_log_level;\n"
        "\n"
        "/* op13 (scripts/vendor_fix.py): true at most 3 times a minute per call site; no \"suppressed\" lines */\n"
        "#include <linux/ratelimit.h>\n"
        "#define OP13_RL() ({ static struct ratelimit_state _op13_rs =\t\t\t\\\n"
        "\tRATELIMIT_STATE_INIT_FLAGS(_op13_rs, 60 * HZ, 3, RATELIMIT_MSG_ON_RELEASE);\t\\\n"
        "\t__ratelimit(&_op13_rs); })\n",
        "op13 (scripts/vendor_fix.py): true at most 3 times",
    ),
    (
        "vendor/oplus/kernel/charger/**/v2/include/oplus_chg.h",
        "\t\telse if (oplus_log_level >= LOG_LEVEL_INFO)                    \\\n"
        "\t\t\tprintk(KERN_INFO \"[INFO]: OPLUS_CHG\" pr_fmt(fmt),      \\\n",
        "\t\telse if (oplus_log_level >= LOG_LEVEL_INFO && OP13_RL())      \\\n"
        "\t\t\tprintk(KERN_INFO \"[INFO]: OPLUS_CHG\" pr_fmt(fmt),      \\\n",
        "oplus_log_level >= LOG_LEVEL_INFO && OP13_RL()",
    ),
    # oplus_fix.py 对 chg_err 的限流（每调用点每 10 秒 3 条）每周期还会打印 "<func>: N callbacks suppressed"
    # （42 分钟 237 行）：保持同等限流但关闭该提示行
    (
        "vendor/oplus/kernel/charger/**/v2/include/oplus_chg.h",
        "static DEFINE_RATELIMIT_STATE(k618_chg_rs, 10 * HZ, 3);",
        "static struct ratelimit_state k618_chg_rs = "
        "RATELIMIT_STATE_INIT_FLAGS(k618_chg_rs, 10 * HZ, 3, RATELIMIT_MSG_ON_RELEASE);",
        "RATELIMIT_STATE_INIT_FLAGS(k618_chg_rs",
    ),
    # 充电 v2 状态行（oplus_charge_info，约每秒一条）
    (
        "vendor/oplus/kernel/charger/**/v2/monitor/oplus_monitor_core.c",
        '\tprintk(KERN_INFO "OPLUS_CHG[oplus_charge_info]: "\n',
        '\tif (OP13_RL())\t/* op13: rate-limited (scripts/vendor_fix.py) */\n'
        '\tprintk(KERN_INFO "OPLUS_CHG[oplus_charge_info]: "\n',
        "op13: rate-limited (scripts/vendor_fix.py)",
    ),
    # 蓝牙 UART 调度：kprobe 处理函数每次重定向都打印一行
    (
        "vendor/oplus/kernel/bluetooth/**/oplus_btuart_ux.c",
        '\t\tpr_info("oplus_btuart_ux: handler: redirecting to oplus_bt_tty workqueue\\n");\n',
        '\t\tif (({ static struct ratelimit_state op13_rs =\t/* op13: rate-limited (scripts/vendor_fix.py) */\n'
        '\t\t\tRATELIMIT_STATE_INIT_FLAGS(op13_rs, 60 * HZ, 3, RATELIMIT_MSG_ON_RELEASE);\n'
        '\t\t\t__ratelimit(&op13_rs); }))\n'
        '\t\t\tpr_info("oplus_btuart_ux: handler: redirecting to oplus_bt_tty workqueue\\n");\n',
        "op13: rate-limited (scripts/vendor_fix.py)",
    ),
    (
        "vendor/oplus/kernel/bluetooth/**/oplus_btuart_ux.c",
        "#include <linux/kprobes.h>\n",
        "#include <linux/kprobes.h>\n#include <linux/ratelimit.h>\t/* op13 (scripts/vendor_fix.py) */\n",
        "#include <linux/ratelimit.h>\t/* op13",
    ),
    # eSIM 的 GPIO ioctl 跟踪（每次 ioctl 输出两行 info）
    (
        "vendor/oplus/kernel/network/**/oplus_network_esim.c",
        "#define OPLUS_GPIO_MSG(a, arg...) \\\n"
        "do { \\\n"
        "\tprintk(KERN_INFO log_fmt(a), __LINE__, GPIO_DEVICE_NAME, __func__, ##arg); \\\n"
        "} while (0)\n",
        "#include <linux/ratelimit.h>\t/* op13: rate-limited per call site (scripts/vendor_fix.py) */\n"
        "#define OPLUS_GPIO_MSG(a, arg...) \\\n"
        "do { \\\n"
        "\tstatic struct ratelimit_state op13_rs = \\\n"
        "\t\tRATELIMIT_STATE_INIT_FLAGS(op13_rs, 60 * HZ, 3, RATELIMIT_MSG_ON_RELEASE); \\\n"
        "\tif (__ratelimit(&op13_rs)) \\\n"
        "\t\tprintk(KERN_INFO log_fmt(a), __LINE__, GPIO_DEVICE_NAME, __func__, ##arg); \\\n"
        "} while (0)\n",
        "op13: rate-limited per call site",
    ),
]

# ---- 按调用点包裹：将单条日志调用语句改写为 "{ if (<每分钟最多 3 次>) <call>; }"，仅依赖 printk.h 已包含
# 的符号（ratelimit_types.h：RATELIMIT_STATE_INIT_FLAGS、__ratelimit），外层花括号保证无括号的 if/else
# 分支语义不变。元素为 (文件 glob, 调用开头文本)。以 **/ 开头的 glob 按路径后缀匹配，同时兼容 OnePlus 13
# 完整树与 build_extra.sh 的单目录副本。括号内计数来自 6.18 开机前 18 分钟日志
RL_MARK = "/* op13: rate-limited (scripts/vendor_fix.py) */"
RL_COND = ("({ static struct ratelimit_state op13_rs = RATELIMIT_STATE_INIT_FLAGS(op13_rs, 60 * HZ, 3, "
           "RATELIMIT_MSG_ON_RELEASE); __ratelimit(&op13_rs); })")
RL_WRAP = [
    # 显示：ADFR，每次刷新率决策一行（378）
    ("**/display-drivers/oplus/SM8750/oplus_adfr.c",
     'ADFR_INFO("auto_mode:%u[%d],sa_min_fps:%u[%d],sw_fps:%u,handled:0x%02x\\n",'),
    # 显示：指纹 HBM 背光等级，每次变化一行（322）
    ("**/display-drivers/oplus/SM8750/oplus_onscreenfingerprint.c", 'OFP_INFO("backlight lvl:%u\\n", bl_level);'),
    # 显示：每次局部刷新区域一行（294）
    ("**/display-drivers/msm/dsi/dsi_panel.c", 'DSI_INFO("[%s] send roi x %d y %d w %d h %d\\n", panel->name,'),
    # 三段式开关：每次面板事件以 pr_err 级别打印（436）
    ("**/tri_state_key/oplus_tri_key.c", 'TRI_KEY_LOG("Notification type:%d, early_trigger:%d",'),
    # Synaptics 触控：每次面板事件与刷新率切换（436 + 340；build_extra.sh）
    ("**/synaptics_hbp/syna_tcm2.c", 'LOGI("Notification type:%d, early_trigger:%d",'),
    ("**/synaptics_hbp/syna_tcm2.c", 'LOGI("shashank:Received fps change old fps:%d new fps:%d\\n",'),
    # 以下计数来自 6.18 运行 42 分钟日志（共 80531 行）
    # 显示：参考移植的 bring-up 跟踪日志（k618_tp_fix.py），pr_err 级别，每次亮屏各一行（496）
    ("**/display-drivers/msm/dsi/dsi_display.c", 'pr_err("k618_disp: prepare\\n");'),
    ("**/display-drivers/msm/dsi/dsi_display.c", 'pr_err("k618_disp: display enable\\n");'),
    ("**/display-drivers/msm/dsi/dsi_panel.c", 'pr_err("k618_disp: panel enable\\n");'),
    # 显示：每次模式切换的传输参数（496）
    ("**/display-drivers/msm/dsi/dsi_display.c",
     'DSI_INFO("mdp_transfer_time=%d, hactive=%d, vactive=%d, fps=%d, h_skew=%d, clk_rate=%llu, h_sync_width=%d,\\'),
    ("**/display-drivers/msm/dsi/dsi_display.c",
     'DSI_INFO("mdp_transfer_time=%d, hactive=%d, vactive=%d, fps=%d, clk_rate=%llu\\n",'),
    # 显示：ADFR 状态重置（495）、面板命令跟踪（484 + 305）、背光寄存器回读（323）、背光延时计数（222）
    ("**/display-drivers/oplus/SM8750/oplus_adfr.c",
     'ADFR_INFO("sa status reset: auto_mode:%u,sa_min_fps:%u,sa_high_precision_fps:%u\\n",'),
    ("**/display-drivers/oplus/SM8750/oplus_adfr.c", 'ADFR_INFO("sa status reset: auto_mode:%u,sa_min_fps:%u\\n",'),
    ("**/display-drivers/oplus/SM8750/oplus_display_panel_cmd.c", 'OPLUS_DSI_DEBUG_DCS("dsi_cmd: %s\\n", buf);'),
    ("**/display-drivers/oplus/SM8750/oplus_display_panel_cmd.c",
     'ADFR_DEBUG("[%s] dsi_cmd: %s, count=%d\\n", panel->oplus_panel.vendor_name,'),
    # （上一条仅在开启 oplus_adfr_idle_min_fps_log 时打印；同函数紧随其后的两条对每条面板命令都打印：
    # 开机前两分钟 22 + 23 行；walunt236，f1d4ff8）
    ("**/display-drivers/oplus/SM8750/oplus_display_panel_cmd.c",
     'ADFR_INFO("[%s] dsi_cmd: %s, count=%d\\n", panel->oplus_panel.vendor_name,'),
    ("**/display-drivers/oplus/SM8750/oplus_display_panel_cmd.c",
     'OPLUS_DSI_INFO("[%s] dsi_cmd: %s\\n", panel->oplus_panel.vendor_name,'),
    ("**/display-drivers/oplus/SM8750/oplus_display_bl.c",
     'OPLUS_DSI_INFO("bl_lvl=%u, read panel reg of 52=%u\\n", bl_lvl, bl_52_lvl);'),
    ("**/display-drivers/oplus/SM8750/oplus_display_bl.c", 'DSI_INFO("invalid disable_delay_bl_count\\n");'),
    # 指纹（uff）：wakelock ioctl，启用/禁用各一行（327 + 327）
    ("**/fingerprints/bsp/uff/driver/fp_driver.c", 'pr_info("%s FP_IOC_WAKELOCK_TIMEOUT_ENABLE\\n", __func__);'),
    ("**/fingerprints/bsp/uff/driver/fp_driver.c", 'pr_info("%s FP_IOC_WAKELOCK_TIMEOUT_DISABLE\\n", __func__);'),
    # Wi-Fi（qca_cld3_peach_v2，源自 OnePlus 15 树：--only qcacld）：每次休眠与唤醒各一行（393 + 384）
    ("**/qcacld-3.0/components/pmo/core/src/wlan_pmo_suspend_resume.c", 'pmo_info("drv wow is enabled");'),
    ("**/qcacld-3.0/components/pmo/core/src/wlan_pmo_suspend_resume.c", 'pmo_info("Host wakeup indication sent to fw");'),
]


def stmt_end(t, i):
    """返回从 t[i] 开始的函数调用语句结尾分号 ';' 之后的下标（支持嵌套括号与字符/字符串字面量）。"""
    j = t.index("(", i)
    depth, k = 0, j
    while k < len(t):
        c = t[k]
        if c in "\"'":
            q, k = c, k + 1
            while t[k] != q:
                k += 2 if t[k] == "\\" else 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                break
        k += 1
    k += 1
    while t[k] in " \t":
        k += 1
    if t[k] != ";":
        sys.exit(f"vendor_fix: call at offset {i} is not a statement")
    return k + 1


def files(pattern):
    if pattern.startswith("**/"):
        # 按完整路径后缀匹配（包含传入目录名本身）：build_extra 复制的 touchpanel/synaptics_hbp
        # 位于 <W>/synaptics_hbp，其文件直接在传入目录下
        tail = "/" + pattern[3:]
        paths = sorted(pathlib.Path(dp, fn) for dp, _dn, fns in os.walk(T) for fn in fns
                       if os.path.join(dp, fn).endswith(tail))
        paths = [p for p in paths if p.is_file() and not p.is_symlink()]
    else:
        paths = sorted(p for p in pathlib.Path(T).glob(pattern) if p.is_file() and not p.is_symlink())
    if not paths and not IF_PRESENT:
        sys.exit(f"vendor_fix: no {pattern} in {T}")
    return paths


n = 0
for pattern, call in RL_WRAP:
    if ONLY and ONLY not in pattern:
        continue
    for p in files(pattern):
        rel = p.relative_to(T)
        t = p.read_text(encoding="utf-8", errors="surrogateescape")
        if f"{RL_MARK} {call}" in t:
            continue
        if t.count(call) != 1:
            sys.exit(f"vendor_fix: {rel}: call found {t.count(call)} times: {call[:70]!r}")
        i = t.index(call)
        e = stmt_end(t, i)
        # 标记紧置于调用前：通过 "<RL_MARK> <call>" 判断文件是否已打补丁
        t = t[:i] + f"{{ if ({RL_COND}) {RL_MARK} " + t[i:e] + " }" + t[e:]
        with open(p, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(t)
        print(f"vendor_fix: {rel}: rate-limited {call[:40]}")
        n += 1

for pattern, old, new, done in FIXES:
    if ONLY and ONLY not in pattern:
        continue
    paths = files(pattern)
    if not paths:
        continue
    for p in paths:
        rel = p.relative_to(T)
        t = p.read_text(encoding="utf-8", errors="surrogateescape")
        if done in t:
            continue
        if t.count(old) != 1:
            sys.exit(f"vendor_fix: {rel}: anchor found {t.count(old)} times: {old.strip()[:70]!r}")
        with open(p, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(t.replace(old, new, 1))
        print(f"vendor_fix: {rel}")
        n += 1
print(f"vendor_fix: {n} fixes applied to {T}")
