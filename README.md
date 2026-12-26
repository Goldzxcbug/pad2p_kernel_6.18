# 一加平板 2 Pro（OPD2413）· Linux 6.18 内核

面向 **一加平板 2 Pro（OPD2413 / erhai，SM8750）** 的 Android Common Kernel **6.18.70** 移植仓库，基于 [palazik/op13_kernel_6.18](https://github.com/palazik/op13_kernel_6.18) 深度适配，默认严格对齐 **Google Android 17 GKI 6.18（`android17-6.18-kg6`）ABI** 与 **cgroup v2 内存控制器 + HybridSwap v2**。

## 平板适配特性

- 完整支持磁吸键盘与触控板（Pogo Pin）、SuperVOOC 闪充、USB RNDIS 共享网络及 OPD2413 关机/重启修复。
- 完整支持 **Droidspaces** 与 **Anland** 容器（Namespaces、Rust Binder、NTSYNC、IPv6 NAT、`tmpfs` 扩展属性与 POSIX ACL），`CONFIG_SYSVIPC` 字段置于 `task_struct` 的 `ANDROID_KABI_RESERVE(1..2)`（单槽 KABI 指针），**零字节 ABI 偏移且保持 `gendwarfksyms --stable` KMI CRC**。
- SM8750 Wi-Fi 栈使用 `qca_cld3_peach_v2`，排除无关 SM8850 `qcacld` 变体。
- `mm_osvelte` 低内存与进程统计路径跳过 Rust ashmem 对象，避免崩溃。
- WALT 与 **风驰游戏内核（HMBird II）** 内核驱动协同构建。ColorOS 原厂闭源 BPF 程序（OPD2413 16.0.7.200 上为 `libhmbird_v1.so` 与 `libhmbird_v2.so`）由系统自带，本仓库不分发闭源二进制。
- 内置 **NoMount** 与 **fgetpriority**。内核本体保持纯净不含内置 KernelSU；核心结构体与 `android17-6.18-kg6` ABI 对齐，**官方预编译 `android17-6.18-kg6` KernelSU / KowSU `.ko` 可直接加载**；开启 `OP13_STRICT_GKI=1` 后更可进一步与官方 `abi.stg`（含 `module_layout = 0xee9c6aa0` 及全量 KMI 符号 CRC）完全对齐，兼容标准带 `__versions` 的 Google GKI 预编译 `.ko`（同时保留 `scripts/build_ksu_lkm.sh` 作为本地应急备用）。

## HMBird II 风驰游戏调度

默认 `/proc/sys/hmbird_II/auto_attach` 为 `1`（零模块自动接管 `/proc/game_opt/game_pid` 中的游戏，若 ColorOS 官方 `gameopt-service` 已原生挂载 `hmbird_II` 则自动让权）。驱动会在开机 5 秒后自动拉起 `oplusHmbirdBpfManager`（每 2 秒重试）以确保先于 `gameopt-service` 就绪；模式 1 接管会话时会应用官方 SM8750 `hmbird` 调频参数（`mul_tl=0`、`target_loads=80/76`、`apply_freq_immediately=1`），将 `COSA`/`gameopt-service` 的 `/proc/oplus_scheduler/sched_assist/pipeline_pids_cpus` 桥接为 HMBird II `prefer_cpu` 提示（并在退出时恢复放宽的 `bind_list` 亲和性掩码）。模式 `0` 完全交由官方 `gameopt-service` 云控管理，模式 `2` 为强制会话模式，仅 root 可修改。

若发生 watchdog 退出、未确认挂载或调频器切换失败，模式 1/2 会锁定当前游戏 PID 防止反复重试，并在退出时将策略切回 WALT；连续两次检测到外部切换调频器也会自动结束会话。重启游戏（新 PID）或切换 `0 -> 1` 可重新武装。

在 `hmbird_II` 激活期间，内核包含以下加固保护：可运行等待超过 100 ms 时放宽插件 CPU 否决；`scx_entity_pool` 按 `task_struct *` 校验归属（防止 `dup_task_struct` 误清父进程状态与 PID 复用残留）；在 `hb_bpf_task_sched_prop()` 中剔除与 `allowed_mask` 不相交的 `prefer_cpu` 提示；补全 `hb_bpf_get_topapp_boost_tbl()`（通过 `/proc/sys/hmbird_II/topapp_boost` 控制）与 `/proc/sys/hmbird_II/perf_mode_req`；在进入 SCX 时临时放宽仅绑在保留/独占核上的多核用户态线程（如 `ControlLooper`）并在退出后异步恢复；将 `hmbird_II` watchdog 超时上限限制在 2 秒。

构建后可运行 `python3 tools/test_hmbird_auto.py` 与 `python3 tools/test_hmbird_detach.py`；实机验证可运行 `python3 tools/pad2p_check.py --duration 90 --interval 1 --label game`，在游戏内确认 `state=enabled`、`scx_ops=hmbird_II` 与双集群调频器状态。

## Erhai（OPD2413）DDR 频点缩放修复

启动参数黑名单屏蔽了 `qcom_geni_serial_init`，以便厂商串口驱动接管高速串口。但 Erhai 原厂设备树仍启用了位于 `0xa9c000` 的未用调试 UART，导致 5 个 interconnect 供应方一直等待其绑定，进而把 DDR 带宽投票锁在最高档。

内核在启用该黑名单时会在内存中仅将该调试 UART 标记为 `disabled`（位于平台设备创建之前），磁盘上的原厂设备树、高速串口、频率上限与系统级依赖检查均不受影响。

准备源码树后可运行 `python3 tools/test_erhai_uart.py`。开机后执行 `python3 tools/pad2p_check.py` 应看到 `debug_uart_status=disabled` 且全部 14 项 `icc_synced.*` 为 `1`；空载时 `ebi_peak_kBps` 应低于 `2147483647`。

## Droidspaces 容器调度与内存保护

内核通过 WALT 唤醒钩子识别容器线程，无需额外守护进程或显示服务。默认模式（`mode=1`）匹配处于子 PID 命名空间且位于 Droidspaces v7 统一 cgroup v2 路径 `/droidspaces/<container>/...` 下的用户态任务（包含 `ds-enter` 会话），不影响宿主机监控、其他沙盒与普通 Android 应用。

- **交互线程（Interactive）**：短运行与休眠交替的延迟敏感线程（25 µs ~ 4 ms 运行、≥500 µs 休眠，满足 100 ms 内两周期或 ≥1 ms 排队等待），排除 I/O 等待、正 nice 值及 batch 策略。
- **实时线程（Realtime）**：`SCHED_RR`/`SCHED_FIFO` 交互线程跳过集群打包并优先复用空闲前核，优先级、亲和性与 RT push 逻辑保持不变。
- **计算线程（Compute）**：高 WALT 需求或持续运行线程，跳过集群打包并使用容器迁移阈值，使负载能及时溢出到大核/超大核，不施加交互频率覆盖。
- **普通与后台线程**：普通线程使用基线 `uclamp_min` 地板；命名空间 PID 1、idle 策略及 systemd 后台切片归为后台线程并受放置上限约束。
- **公平唤醒抢占保护**：优先尊重厂商决策；默认开启 `preempt_guard=1`，不抢占高有效优先级或同进程同优先级线程。
- **内存回收保护（支持 CGv2 / CGv1 双模式）**：活跃交互/计算线程可为其所属容器内存组标记 800 ms 保护窗（兼容 `/sys/fs/cgroup/droidspaces/<container>` 及其委托子组，也兼容 `/dev/memcg/droidspaces/<container>`）。保护窗内全局 `kswapd` MGLRU 扫描会将该组局部 swappiness 上限压至 `ds_sched_mem_swappiness`（默认 80，原厂默认 160），直扫、主动回收与低优先级紧急回收保持原逻辑。
- **运行队列压力提示（实验性，默认关闭）**：通过 `ds_sched_pressure` 控制。

所有控制节点位于 `/proc/sys/kernel/ds_sched_*`：

| 后缀 | 默认值 | 说明 |
| --- | ---: | --- |
| `mode` | 1 | `0` 关闭，`1` 仅针对 Droidspaces，`2` 应用于所有子 PID 命名空间 |
| `preempt_guard` | 1 | `1` 保留同进程同优先级与高优先级公平调度，`0` 恢复激进额外抢占 |
| `mem_guard` | 1 | `0` 恢复原始 MGLRU 回收平衡（需 MEMCG 与 LRU_GEN） |
| `mem_swappiness` | 80 | 容器内存保护激活时全局 `kswapd` MGLRU swappiness 上限（0–200） |
| `mem_hits` | 只读 | 内存保护成功压低 swappiness 的扫描命中次数 |
| `pressure` | 0 | `0` 关闭，`1` 启用放置+频率提示，`2` 仅放置，`3` 仅频率投票 |
| `hold_ms` | 800 | 唤醒历史与活跃标记保持时长（ms） |
| `uclamp_min` / `boost_uclamp_min` | 192 / 384 | 普通与交互线程的 WALT 利用率地板（受原生 clamp 约束） |
| `bg_uclamp_max` | 768 | 后台线程放置上限 |
| `prime_util` | 448 | 交互线程优先搜索最高算力集群的利用率阈值 |
| `upmigrate` / `downmigrate` | 65 / 45 | 非后台容器线程迁移阈值（百分比） |
| `enqueue_us` | 3000 | 目标 CPU 入队投票持续时长（µs，`0` 关闭，最大 `4000`） |
| `down_hold_us` | 20000 | 交互期间降频最小保持时长（µs） |
| `smart_freq_uncap` / `bouncing_bypass` | 1 / 1 | 允许交互策略放宽厂商两项软限频 |

主机侧策略单测运行 `python3 tools/test_ds_sched.py`；实机验证运行 `python3 tools/pad2p_check.py --container Ubuntu26 --duration 90 --interval 1 --label world`。

## 启动镜像产物

[构建工作流](.github/workflows/build.yml) 产出 `boot-full.img` 与 `AnyKernel3-pad2p.zip`（当手动勾选 `ksu_lkm != none` 时附带对应本地 KernelSU LKM）。测试前请务必先备份对应 ROM 版本的原厂 `boot` 镜像；解锁 Bootloader 后可使用 `fastboot boot boot-full.img` 临时启动测试。

- `boot-full.img`：包含全部 6.18 驱动层与 [OPD2413 AVB 属性](device/op13/stock/avb-boot.txt) 的 96 MiB 完整启动镜像。刷入前请确认安全补丁日期与 ROM 匹配。
- `AnyKernel3-pad2p.zip`：仅替换当前槽位 `boot` 中的内核本体，完整保留原厂镜像头与 AVB 属性，刷入前校验设备型号并尝试自动备份原厂 boot 到 Download 目录，不触碰 `init_boot`。

## 问题排查与日志抓取

已开机（需 root）抓取日志：

```bash
adb shell "su -c 'logcat -b all -d -v threadtime'" > logcat.txt
adb shell "su -c 'dmesg'" > dmesg.txt
```

如果卡开机或异常重启，长按 **电源 + 音量上** 重启回正常内核后提取 `pstore` 日志：

```bash
adb shell "su -c 'cat /sys/fs/pstore/console-ramoops*'" > log.txt
```

若遇到极早期黑屏、卡 Logo 或自动冷重启导致常规 `pstore` 抓不到日志的情况，可在工作流勾选 `logger=true`（或本地构建设置 `OP13_LOGGER=1`）。它会启用 [tools/prep_logger.sh](file:///home/gold/文档/仓库/op13_kernel_6.18/tools/prep_logger.sh)：早期预留 ramoops、锁定前 96 KiB 启动开头日志不被覆盖、将失败的 BPF verifier 报错打入内核日志、60 秒未起 `zygote` 时自动 dump 阻塞任务与全核栈，并拦截自动重启以便长按 **电源 + 音量上** 保住完整现场。

## 工作原理

6.6 时代的厂商驱动无法直接加载到 6.18 内核，因此构建流程会为 6.18 完整重编 700+ 个内核与厂商模块，并逐项校验全部导出符号 CRC：

1. **GKI 内核**（[`tools/prep_common.sh`](tools/prep_common.sh)、[`tools/config_gki.sh`](tools/config_gki.sh)）：Google ACK 6.18.70，合入厂商所需的钩子、6.6 兼容修补、ColorOS 16 纯 boot memcg v2 桥接、Droidspaces KABI 补丁及 ABI 安全性能优化。
2. **SoC 驱动**（[`scripts/build_soc.sh`](scripts/build_soc.sh)、[`configs/op13_overrides.bzl`](configs/op13_overrides.bzl)）：基于一加 SM8850 内核树为 `sun`（SM8750）适配编译时钟、pinctrl、互联、电源、IOMMU、存储、USB、PCIe 等驱动。
3. **高通 Techpack**（[`scripts/build_tp.sh`](scripts/build_tp.sh)、[`scripts/tp_op13_fix.py`](scripts/tp_op13_fix.py)）：显示、GPU、DSP、安全世界（KeyMint/SMC）与多媒体驱动。
4. **一加厂商驱动与 WALT**（[`scripts/build_vendor.sh`](scripts/build_vendor.sh)、[`scripts/build_walt.sh`](scripts/build_walt.sh)、[`scripts/build_display.sh`](scripts/build_display.sh)）：直接解析一加 Bazel 定义，优先编译一加 13（SM8750）源码，含 HybridSwap v2、充电、Wi-Fi、Pogo 键盘、一加显示扩展与 WALT/HMBird II。
5. **打包镜像**（[`scripts/build_bootimg.sh`](scripts/build_bootimg.sh)）：将 6.18 驱动层与模块列表压成 zstd 内置 initramfs，在 Bootloader 的 `vendor_boot`/`init_boot` 之后解压覆盖（`initramfs_last`），因此只需刷 `boot` 分区即可完整启动，不改原厂 `vendor_boot`、`init_boot`、`vendor_dlkm` 和设备树。

### SM8750 CoreSight

严格 GKI 模式下，SoC 阶段完成后自动运行 [build_coresight.sh](scripts/build_coresight.sh)。ACK 提供 CoreSight 框架、Funnel、Replicator、ETM4x 和 TRBE。脚本在独立目录中编译另外 13 个模块，沿用 OPD2413 原厂加载清单。

- 从 ACK 6.18 构建 TMC、STM、CTI、TPDM、TPDA、TNOC 和 Dummy。TNOC 使用原厂模块名 `coresight-trace-noc.ko`。TPDM 支持静态节点，TPDA 可读取 SM8750 的按端口配置。
- 从高通源码构建 TGU、CSR、Remote ETM、Secure ETR、QMI 和 UETM。适配补丁只应用到临时源码副本。Secure ETR 与普通 ETR 共用 ACK 的驱动锁，SCMI 客户端和 STM 核心由 SoC 提供。

已有 GKI 和 SoC 构建产物时，可执行 `bash scripts/build_coresight.sh` 单独重建。输出在 `out/coresight/modules/`。打包阶段核对模块 Build ID、加载顺序和关键导入符号。非严格模式沿用原有高通构建流程。

硬件验证时先通过 `/proc/modules`、`/sys/bus/coresight/devices/` 和内核日志检查模块加载与设备绑定，再验证休眠唤醒和实际追踪。编译和 ABI 校验无法覆盖 XPU 权限、远端固件响应或安全缓冲区交接。

### GKI 6.18 ABI、完全对齐开关（`OP13_STRICT_GKI`）、memcg v2 与构建选项

所有构建默认面向 **Google Android 17 GKI 6.18（`android17-6.18-kg6`）ABI** 与 **cgroup v2 内存控制器**（`CONFIG_MEMCG_V1=n`、HybridSwap v2、ColorOS 16 纯 boot v2 兼容），构建全程启用 `KBUILD_GENDWARFKSYMS_STABLE=1`，并将 Droidspaces 所需 `CONFIG_SYSVIPC` 放入 `task_struct` 的 `ANDROID_KABI_RESERVE(1..2)`（单槽指针，不改变 `task_struct` KMI CRC），`selinux_state` 保持官方 112 字节。无论开启或关闭风驰（`OP13_HMBIRD=1/0`），内核均保留 `CONFIG_SCHED_CLASS_EXT=y`。

- **默认模式（`OP13_STRICT_GKI=1`，推荐）**：完整对齐 Google 官方 `abi.stg` 与默认硬化/调度策略——恢复 `BFQ`/`BLK_ICQ`/`BLK_WBT`（保留 ADIOS 默认调度）、恢复 ACK 原生 `HWMON`（含 `NVME_HWMON`/`THERMAL_HWMON`）与 `CORESIGHT`（含 `ETM4X`/`TRBE`、`coresight-funnel` GPU `.prepare` 修复及全部 9 项 TRBE 勘误，共恢复全部 71 项 CPU 勘误/workaround 与 `timer_unstable_counter_workaround`）、恢复 `KFENCE=500ms`/`DAMON`/`RCU_LAZY_DEFAULT_OFF`/`MODULE_SIG_SHA1`/`USB4`/`NET_VENDOR_*`、保留 5 个 KMI 模块（`can-dev`/`can`/`6lowpan`/`ieee802154`/`mac802154`，对齐原厂 `system_dlkm.load`）、默认启用 `sched_proxy_exec` 及官方硬化启动参数（保留 Hardened Usercopy、Panic on Oops；仅保留纯 boot 移植必需的 `op13_modload_tolerate=1` 与 `STATIC_USERMODEHELPER=n`），关闭 `TLS`/`BPF_STREAM_PARSER`，使用兼容版 BBRv3，跳过 pipe/AccECN/fault_retry 补丁。编译阶段（`Module.symvers`）与打包阶段（`vmlinux.symvers` + 最终入包 `.ko`）双重强制校验，实现 `module_layout == 0xee9c6aa0` 与官方 `abi.stg` **10,113 / 10,113 全量 KMI 符号 0 缺失、0 不一致**，官方预编译 `android17-6.18-kg6` KernelSU / KowSU `.ko` 可直接加载。
- **性能激进模式（`OP13_STRICT_GKI=0`，手动可选）**：保持核心 18 结构体零偏移；开启 BBRv3、TLS、BPF_STREAM_PARSER、ADIOS、LZ4、AutoFDO、非 Oryon 勘误裁剪、高通厂商 CoreSight/HWMON、关闭 BFQ/BLK_WBT/DAMON 以及性能启动参数（`kasan=off hardened_usercopy=off`）；同样默认启用 WALT + `sched_assist` 的 Linux 6.18 Proxy Execution（`sched_proxy_exec`）支持（注意该模式 `module_layout` 与官方不同，加载外部预编译模块请使用默认 `OP13_STRICT_GKI=1`）。

[构建工作流](.github/workflows/build.yml) 采用**纯手动触发（`workflow_dispatch`）**，所有构建选项按界面顺序列出如下：

| 序号 | 工作流选项 | 本地环境变量 | 默认值 | 说明 |
|---:|---|---|---|---|
| 1 | `hmbird` | `OP13_HMBIRD` | `0` | 启用风驰游戏内核 \| HMBird II 钩子、SELinux 规则与 `oplus_bsp_sched_ext.ko`（默认关闭 = 纯 WALT，开/关均保持 `android17-6.18-kg6` ABI 兼容） |
| 2 | `strict_gki` | `OP13_STRICT_GKI` | `1` | **对齐 Google KMI 基线（默认打开）**：双层校验 `abi.stg` 全量 10,113/10,113 KMI CRC（`module_layout=0xee9c6aa0`）、26 项关键结构体、ACK 原生 CoreSight/HWMON 与官方默认硬化参数（与 `OP13_MEMCOMP=1` 互斥） |
| 3 | `memcomp` | `OP13_MEMCOMP` | `0` | 使用实验性 [memcomp](perf/memcomp) 替代 zram（与 `OP13_STRICT_GKI=1` 互斥） |
| 4 | `kname` | `OP13_KNAME` | `-android17-6.18-kg6-Gold_Bug` | 自定义内核版本后缀（生成 `6.18.<n>$OP13_KNAME`） |
| 5 | `ksu_lkm` | `OP13_KSU_LKM` | `none` | 可选本地编译 KernelSU LKM（`none` / `all` / `kowsu` / `kernelsu` / `bakasu`） |
| 6 | `logger` | `OP13_LOGGER` | `0` | 可选启动排障日志（[tools/prep_logger.sh](tools/prep_logger.sh)：早期 ramoops、锁头日志、超时 dump、拦截自动重启） |
| 7 | `bbr3` | `OP13_BBR3` | `1` | 启用 BBRv3 拥塞控制与 `fq` 队列（对齐 KMI 基线时自动使用零偏移兼容版 BBRv3 并保留 ACK `bbr1`） |
| 8 | `adios` | `OP13_ADIOS` | `1` | 启用 ADIOS I/O 调度器（对齐 KMI 基线时同时保留官方 BFQ/BLK_ICQ/BLK_WBT） |
| 9 | `autofdo` | `OP13_AUTOFDO` | `1` | 启用编译器与代码生成优化（Oryon-1、Polly、AutoFDO、16B 对齐、ARMv8 NEON LZ4 与硬件加密） |
| 10 | `backports` | `OP13_BACKPORTS` | `1` | 启用上游热路径回移与系统调优（MM/FS 回移、SLUB Sheaves、BBML2、RCU/F2FS/Binder；对齐 KMI 时自动过滤影响 ABI 项） |

`tools/prep_common.sh` 会写入 `src/common/.op13_prep_stamp` 印记：相同选项/补丁重复构建时直接跳过重打，保留 Kbuild 增量缓存；切换任意开关时给 `scripts/build.sh` 传入 `--reset-common` 即可自动重置 `src/common`（旧总开关 `OP13_PERF=0` 仍向下兼容，可将第 7–10 项默认统一关闭）。

### 严格模式下的 BBRv3

默认 `OP13_STRICT_GKI=1 OP13_BBR3=1` 构建将 BBRv3 注册为 `bbr`，保留 ACK 的 BBRv1 为 `bbr1` 和原有 BPF kfunc。默认队列为 `fq`。Android 可在启动后覆盖这些设置。可在设备上用 `cat /proc/sys/net/ipv4/tcp_available_congestion_control` 查看可用算法，用 `cat /proc/sys/net/ipv4/tcp_congestion_control` 查看当前默认值。有相应权限时，执行 `sysctl -w net.ipv4.tcp_congestion_control=bbr1` 可让后续新连接默认使用 v1，改回 `bbr` 即恢复 v3。

[构建脚本](tools/perf_tune.py) 只提取 [0002](perf/patches/0002-bbr3.patch) 中的算法源码，再应用 [严格模式适配](perf/strict)。主状态占用原有 104 字节，额外状态使用 `sock` 的 KABI 槽 1–5（避开厂商 `oplus_network_linkpower_module` 读取的槽 7），ACK 暂存用 `tcp_sock` 槽 1，发送快照用 `sk_buff` 槽 2（重传下发 clone 时自动清零，避免触发 Wi-Fi 驱动 WMM 加速误判）。更新 ACK 时须复核这些槽是否仍空闲。保留 64 位时间戳、原有回调表与 20 字节 `TCP_CC_INFO`，不提供 v3 扩展诊断字段、低延迟 ECN 路由选项和 0010 AccECN 回移。普通 ECN 仍由 ACK 处理。

### 上游移植修复记录

| 模块 | 6.18 上的问题 | 修复方案 |
|:--|:--|:--|
| 显示（Display） | DRM 设备无法打开（6.12+ 要求声明无符号文件偏移） | 在一加 13 显示驱动中补齐声明（test-66） |
| GPU | 经 shmem 分配大块 GPU 缓冲会被 ColorOS 应用内存上限拒绝，导致截屏黑屏、Telegram 与息屏显示花屏 | KGSL 改用自带页池（test-68） |
| 视频（Video） | 6.18 videobuf2 拒绝无锁缓冲队列，硬解打开失败回退软解 | 为视频元数据队列补齐互斥锁（test-68） |
| 调度器 | 一加调度模块未适配 6.18 休眠任务延迟出队（delayed dequeue） | 完成 6.18 适配（test-64） |
| 内存 | 一加自带 zsmalloc 副本早于 6.17 重构 | HybridSwap 复用内核原生 zsmalloc 并优先于内置 zram 加载（test-67） |
| 内存（UX 池） | `uxmem_opt` 返回带残留引用的 slab 页并阻止大分配回退 vmalloc，导致渲染花屏与 Vulkan 报错 | 改为返回 frozen 页并保留原始分配标志（test-70） |
| 移动数据 | 6.18.65 要求 SMMU unmap 上报范围，否则残留旧页表导致开机 12 秒 panic | 修复高通 SMMU 驱动上报每次 unmap 范围（test-75） |
| 启动镜像大小 | 未压缩驱动层超出 96 MiB `boot` 分区上限无法直刷 | 驱动层改用 zstd 压缩并内置完整 cmdline（源自 JlANBA，test-75） |
| 移动数据（rmnet） | 一加 13 的 `rmnet_shs`/`rmnet_perf` 在 6.18 编译失败，回退一加 15 版缺少 `/proc/shs` 导致 `shsusrd` 死循环重连 | 修复一加 13 源码并恢复编译（源自 walunt236，test-81） |
| 一加驱动回退 | `mm_osvelte`、`shutdown_detect`、`io_metrics` 曾编译失败回退一加 15 版；一加 15 `memleak_detect` 带 6.12 slab 结构导致内存损坏 | 恢复一加 13 源码编译、剔除 `memleak_detect` 并加入未审查回退门禁（test-81） |
| GPU 调频 | SoC 自带 GPU governor 抢注 `msm-adreno-tz` 导致 KGSL 调频失效 | 剔除 SoC 重复 governor，由 KGSL 内置版本接管（test-71） |
| 刷机校验 | 缺少原厂 AVB footer 属性会导致 KeyMint 判定降级并重启进 recovery | 使用固定版本 `avbtool` 写入原厂 OS 版本与安全补丁属性（test-86） |
| 隐私安全 | 6.18 移除 Android netlink 路由权限补丁；FUSE 零宽字符可绕过 `Android/data` 校验 | 回移 Android netlink 权限检查并在内核拦截伪装不可见字符路径（test-82） |
| Wi-Fi | 一加 13 `qcacld` 因 6.13 接口变更编译失败 | 修复并恢复编译一加 13 `qcacld`（test-87） |
| 重启 kCFI 崩溃 | `cnss2` 与 `qcacld` 回调参数类型不一致触发 kCFI panic | 统一两边回调签名并在构建时校验（test-81） |
| 快充识别 | 6.18 新增 USB 充电类型导致 `APPLE_BRICK_ID` 枚举偏移，100 W 充电器误判为 500 mA | 在驱动内将固件 9 映射回内核 `APPLE_BRICK_ID`（test-95） |
| 基带（test-96） | ColorOS 17 上可能向基带分配已禁用保留内存 | 跳过已禁用与未分配内存区域（JlANBA） |
| 热点（test-96） | 切换信道时可能向锁辅助函数传入空 `wiphy` | 在 [vendor_fix618.py](scripts/vendor_fix618.py) 中改用设备 `wiphy` |
| IPA（test-97） | GSI 通道启动超时可能触发内核 panic | 释放互斥锁并返回错误（walunt236） |

## 构建指南

在 GitHub Actions 中手动触发 [build.yml](.github/workflows/build.yml) 并勾选所需构建选项，或在本地使用统一入口脚本 [scripts/build.sh](scripts/build.sh) 构建（宿主机依赖见 `build.yml`）：

```bash
bash scripts/fetch.sh                       # 拉取固定版本内核与驱动源码
bash scripts/build.sh                       # 完整构建 -> out/boot/boot-full.img 与 AnyKernel3-pad2p.zip

# 常用组合示例：
OP13_HMBIRD=1 bash scripts/build.sh --reset-common          # 开启风驰游戏内核 / HMBird II（默认关闭为纯 WALT）
OP13_STRICT_GKI=0 bash scripts/build.sh --reset-common      # 可选：非严格性能模式（原版 BBRv3 补丁 / 勘误裁剪 / 高通 CoreSight）
OP13_BBR3=0 OP13_ADIOS=0 bash scripts/build.sh --reset-common  # 独立关闭 BBRv3 或 ADIOS 等单项改进
bash scripts/build.sh --from vendor                         # 从 vendor 阶段续编（vendor -> display -> bootimg -> ak3）
OP13_KSU_LKM=kowsu bash scripts/fetch.sh --lkm-only kowsu   # 可选：拉取本地应急 LKM 源码
bash scripts/build_ksu_lkm.sh kowsu                         # 可选：本地应急编译 LKM
```

修改配置或补丁后可运行全套主机回归与 ABI 校验：

```bash
python3 tools/test_gki_abi.py               # pahole 结构体零偏移 + OP13_STRICT_GKI=1 实测 module_layout=0xee9c6aa0
python3 tools/check_gki_abi.py --check-stg  # 对照官方 abi.stg 检查 10,113 个 KMI 符号 CRC 与结构体大小
python3 tools/test_memcg_v2.py
python3 tools/test_ds_sched.py
python3 tools/test_pad2p_bpf.py
python3 tools/test_bbr3.py                  # 默认严格性能构建后，对比原补丁与兼容版的模拟 ACK 序列
python3 tools/test_erhai_uart.py
python3 tools/test_hmbird_auto.py
python3 tools/test_hmbird_detach.py
```

## 致谢

- [palazik/op13_kernel_6.18](https://github.com/palazik/op13_kernel_6.18)：上游 SM8750 6.18 移植基线。
- [JiaqiLi404/android_kernel_618_for_sm8550](https://github.com/JiaqiLi404/android_kernel_618_for_sm8550)：小米 13 Pro（SM8550）6.18 移植方案与模块层思路来源。
- [OnePlusOSS](https://github.com/OnePlusOSS)：SM8850/SM8750 开源内核与模块树。
- [JlANBA/op13_kernel_6.18](https://github.com/JlANBA/op13_kernel_6.18) 与 **Shaosu（[op13_hmbird_II_6.18](https://github.com/JlANBA/op13_hmbird_II_6.18)）**：zstd 压缩直刷、AnyKernel3 打包、HMBird II 6.18 移植与多项修复。
- [walunt236/op13_kernel_6.18](https://github.com/walunt236/op13_kernel_6.18)：性能调优配置、上游回移补丁、AutoFDO、NEON LZ4、一加 13 驱动恢复与 AVB 打包。
- [KOWX712/KernelSU](https://github.com/KOWX712/KernelSU)、[tiann/KernelSU](https://github.com/tiann/KernelSU)、[Baka-SU/BakaSU](https://github.com/Baka-SU/BakaSU)：KernelSU LKM 生态。
- [maxsteeel/nomount](https://github.com/maxsteeel/nomount)（NoMount）、[aerath-stuff/fgetpriority](https://github.com/aerath-stuff/fgetpriority)（fgetpriority）、[osm0sis/AnyKernel3](https://github.com/osm0sis/AnyKernel3)（AnyKernel3）、[firelzrd/adios](https://github.com/firelzrd/adios)（ADIOS）、[google/bbr](https://github.com/google/bbr)（BBRv3）、Google（ACK 6.18）及 Qualcomm。

## 许可证

遵循 GPL-2.0 协议，详见 [LICENSE](LICENSE)。
