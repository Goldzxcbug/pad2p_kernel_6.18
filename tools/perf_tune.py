#!/usr/bin/env python3
"""perf_tune.py <kernel src> <perf dir>：面向 ACK 6.18 的性能调优源码改动，
在 OP13_PERF=1 时由 tools/prep_common.sh 调用（配套配置见 perf/gki.conf 与 tools/config_gki.sh）。
移植自 walunt236/op13_kernel_6.18（opt/apply_inject.py），基于 6.18.67：

- ADIOS（I/O 调度器）与 BBRv3（TCP 拥塞控制），以及回移植至 6.18.67 的新版内核热路径
  （folio_zero_user、CONT_PTE vmap、MGLRU、页释放、pipe、poll、pid、namei、文件锁、
  bio 缓存、zs_free、AccECN），位于 perf/patches 与 perf/backports
- 用 memcomp 替代 zram（OP13_MEMCOMP=1；实验性），位于 perf/memcomp
- 为高频缓存启用 SLUB 每 CPU sheaves，并将 Oryon 标记为无 TLB 冲突异常的 BBML2
- 面向一加 13 Oryon 核心的代码生成（-mcpu=oryon-1），对内核热路径及 17 个厂商模块启用 -O3，
  16 字节函数对齐，AutoFDO 禁用机器函数拆分（未采用原分支的 ThinLTO：GitHub runner 链接时 OOM）
- NEON 加速 LZ4 解压（EROFS、zram），位于 perf/lz4armv8.S
- f2fs（合并后台 GC、ATGC、50 ms 紧急 GC、fsync 阈值）、dentry 缓存压力、
  NEXT_BUDDY/LB_MIN 以及更大的 SELinux AVC 缓存

每项改动均按唯一锚点校验（必须恰好匹配一次），已应用则自动跳过，保证幂等。"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

C = PERF = None
changed = []


def path(rel):
    p = os.path.join(C, rel)
    if not os.path.exists(p):
        sys.exit(f"perf_tune: {rel} missing")
    return p


def read(rel):
    return open(path(rel), encoding="utf-8", errors="surrogateescape").read()


def write(rel, text):
    with open(os.path.join(C, rel), "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)
    changed.append(rel)


def edit(rel, old, new, done=None):
    """在 rel 中将 old 替换为 new（仅一次）；若已存在 `done`（默认即 new）则跳过"""
    t = read(rel)
    if (done or new) in t:
        return
    if t.count(old) != 1:
        sys.exit(f"perf_tune: {rel}: anchor found {t.count(old)} times: {old[:70]!r}")
    write(rel, t.replace(old, new, 1))


def clang_takes(*flags):
    """检查 PATH 上的编译器（来自 scripts/env.sh）是否接受指定编译选项"""
    r = subprocess.run(["clang", "--target=aarch64-linux-gnu", "-x", "c", "-c", "-", "-o", os.devnull, *flags],
                       input=b"int f(int a) { return a + 1; }\n", capture_output=True)
    return r.returncode == 0


# 在 OP13_STRICT_GKI=1（--strict-gki）下跳过的会改动公开结构体/枚举/KMI CRC 的补丁
STRICT_GKI_SKIP_PATCHES = {
    "0002-bbr3.patch",
    "0009-fs-pipe-epollet-selective-wakeup.patch",
    "0010-net-tcp-accecn-7.0-completion-and-unlock.patch",
}


# ---- ADIOS 与 BBRv3（perf/patches）；新版内核热路径（perf/backports）；memcomp ----
def strict_bbr3():
    """只提取上游算法，独立编译，保留 ACK 的 bbr_* kfunc 和 GKI 头文件。"""
    core = Path(PERF, "strict/bbr3-core.patch")
    algo = Path(PERF, "strict/bbr3-algorithm.patch")
    upstream = Path(PERF, "patches/0002-bbr3.patch")
    src = "net/ipv4/tcp_bbr.c"
    dst = "net/ipv4/tcp_bbr3.c"
    git = ["git", "-C", C, "apply"]
    applied = subprocess.run(git + ["--reverse", "--check", core], capture_output=True).returncode == 0
    if not applied:
        subprocess.run(git + ["--check", core], check=True)

    # 在临时目录中只应用 tcp_bbr.c，避免公开结构体的补丁进入源码树。
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp, src)
        work.parent.mkdir(parents=True)
        shutil.copyfile(path(src), work)
        apply = ["git", "apply", "--include=" + src]
        if applied:
            subprocess.run(apply + ["--reverse", core], cwd=tmp, check=True)
        for patch in (upstream, algo):
            subprocess.run(apply + [patch], cwd=tmp, check=True)
        # 隔离 v3 私有类型与函数名，保留 info->bbr_* 的 UAPI 成员名。
        code = re.sub(r"(?<!->)\bbbr_", "bbr3_", work.read_text())
        code = re.sub(r"\bstruct bbr\b", "struct bbr3", code)
        if "struct tcp_congestion_ops tcp_bbr3_cong_ops " not in code:
            sys.exit("perf_tune: failed to generate strict BBRv3")
    exists = Path(C, dst).exists()
    if exists and read(dst) != code:
        sys.exit(f"perf_tune: unexpected {dst}, refusing to overwrite")
    if not applied:
        subprocess.run(git + [core], check=True)
        changed.append(core.name)
    if not exists:
        write(dst, code)


def patches(d, skip=()):
    for p in sorted(os.listdir(os.path.join(PERF, d))):
        if not p.endswith(".patch"):
            continue
        if p in skip:
            continue
        pp = os.path.join(PERF, d, p)
        git = ["git", "-C", C, "apply"]
        if subprocess.run(git + ["--reverse", "--check", pp], capture_output=True).returncode == 0:
            continue
        r = subprocess.run(git + ["--check", pp], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"perf_tune: {p} does not apply:\n{r.stderr[-1500:]}")
        subprocess.run(git + [pp], check=True)
        changed.append(p)


# ---- 代码生成优化 ----
POLLY = "-mllvm -polly -mllvm -polly-vectorizer=stripmine"
O3 = "-O3 -mno-global-merge"	# LLVM 在 -O3 下的 GlobalMerge 会破坏每 CPU 变量的 BTF


def codegen():
    tune = ("-mcpu=oryon-1 -Xclang -target-feature -Xclang -spe -fno-semantic-interposition "
            "-fno-math-errno -falign-loops=16 -mllvm -enable-ext-tsp-block-placement=1 "
            "-mllvm -partial-unrolling-threshold=16 -mllvm -enable-load-pre -mllvm -enable-constraint-elimination "
            "-mllvm -enable-misched=true -mllvm -misched-postra=true "
            "-mllvm -enable-aarch64-lsr-cost-opt -mllvm -enable-aarch64-or-like-select "
            "-mllvm -enable-loop-distribute -mllvm -vectorizer-min-trip-count=2")
    if not clang_takes(*tune.split()):
        sys.exit("perf_tune: the compiler refuses the Oryon tuning flags (LLVM 22 needed)")
    polly = POLLY if clang_takes("-O3", *POLLY.split()) else ""
    if not polly:
        # 部分发行版将 Polly 作为独立的 LLVM pass 插件打包。
        resource = subprocess.check_output(["clang", "-print-resource-dir"], text=True).strip()
        plugin = os.path.realpath(os.path.join(resource, "../../LLVMPolly.so"))
        flag = f"-fpass-plugin={plugin}"
        if os.path.isfile(plugin) and clang_takes("-O3", flag, *POLLY.split()):
            polly = f"{flag} {POLLY}"
    if polly:
        print(f"perf_tune: Polly enabled: {polly}")
    else:
        print("perf_tune: the compiler has no Polly: its loop optimisations left out")
    # arch/arm64/Makefile：作用于内核本体及所有针对其构建的模块
    edit("arch/arm64/Makefile", "CC_FLAGS_NO_FPU\t:= -mgeneral-regs-only\n",
         "CC_FLAGS_NO_FPU\t:= -mgeneral-regs-only\n# op13 perf: Oryon (tools/perf_tune.py)\n"
         f"KBUILD_CFLAGS += {tune}\n", done="# op13 perf: Oryon")

    # 对热路径启用 -O3（按单目标文件或整个目录）
    o3 = {
        "block": ["adios", "blk-cgroup"],
        "drivers/android": ["binder", "binder_alloc"],
        "kernel/sched": ["fair", "core"],
        "mm": ["slub", "page_alloc", "memory", "filemap", "memcontrol", "memcontrol-v1", "rmap",
               "pgtable-generic", "vmscan", "vmstat", "mmap_lock", "swap", "vmalloc", "mprotect",
               "vma", "mmap", "huge_memory", "madvise", "zsmalloc"],
        "fs/f2fs": ["data", "node", "file", "compress"],
        "fs": ["dcache", "namei", "file", "seq_file", "file_table", "read_write"],
        "net/core": ["dev", "skbuff"],
        "net/ipv4": ["tcp", "tcp_input", "tcp_output", "tcp_bbr", "tcp_rate"],
        "security/selinux": ["avc", "hooks"],
        "kernel/locking": ["spinlock", "qspinlock", "rwsem", "mutex"],
        "kernel/time": ["sched_clock", "tick-sched"],
        "fs/proc": ["task_mmu"],
        "kernel": ["softirq", "workqueue", "seccomp"],
        "kernel/futex": ["core", "waitwake"],
        "arch/arm64/kernel": ["syscall", "ptrace"],
        "arch/arm64/mm": ["fault", "contpte"],
        "net/ipv4/netfilter": ["ip_tables"],
    }
    whole = {"lib/zstd": f"{O3} {polly}", "lib": O3, "lib/crc": f"{O3} {polly}",
             "lib/crypto": f"{O3} {polly}", "crypto": O3}
    mark = "# op13 perf: -O3 (tools/perf_tune.py)\n"
    for d in sorted(set(o3) | set(whole)):
        rel = f"{d}/Makefile"
        t = read(rel)
        if mark in t:
            # 切换工具链时仅刷新本脚本生成的编译参数。
            if d in ("lib/zstd", "lib/crc", "lib/crypto"):
                before, _, after = t.partition(mark)
                updated, count = re.subn(r"^ccflags-y \+= " + re.escape(O3) + r".*$",
                                         f"ccflags-y += {whole[d].strip()}", after, flags=re.M)
                if count != 1:
                    sys.exit(f"perf_tune: unexpected generated flags in {rel}")
                if updated != after:
                    write(rel, before + mark + updated)
            continue
        for o in o3.get(d, []):
            path(f"{d}/{o}.c")
        lines = [f"CFLAGS_{o}.o += {O3}" for o in o3.get(d, [])]
        if d in whole:
            lines.append(f"ccflags-y += {whole[d].strip()}")
        write(rel, t + ("" if t.endswith("\n") else "\n") + mark + "\n".join(lines) + "\n")
    # lib/lz4 自身已带有 -O3
    edit("lib/lz4/Makefile", "ccflags-y += -O3\n", f"ccflags-y += {O3}\n")

    # 17 个高频厂商模块启用 -O3（通过 Makefile.lib 的 c_flags 按模块名匹配）
    hot = ("sched_walt msm_kgsl msm_drm ipam oplus_bsp_hybridswap_zram qca_cld3_peach_v2 rmnet_core "
           "rmnet_perf rmnet_shs rmnet_offload gsim ipanetm oplus_bsp_synaptics_tcm2 oplus_locking_strategy "
           "oplus_binder_strategy sched_penalty qrtr")
    edit("scripts/Makefile.lib", "\t\t $(basename_flags) $(modname_flags)\n",
         "\t\t $(basename_flags) $(modname_flags)\n# op13 perf: hot vendor modules at -O3 (tools/perf_tune.py)\n"
         f"OP13_HOT_MODS := {hot}\n"
         f"c_flags += $(if $(and $(part-of-module),$(filter $(OP13_HOT_MODS),$(call name-fix-token,$(modname)))),{O3})\n",
         done="# op13 perf: hot vendor modules")
    # -O3 内联会使部分厂商模块函数栈帧超过 2 KB（camera_extension、qca_cld3_peach_v2）：
    # 树外模块放宽至 3 KB（16 KB 内核栈）；内核本体保持原阈值
    edit("scripts/Makefile.extrawarn", "KBUILD_CFLAGS += -Wframe-larger-than=$(CONFIG_FRAME_WARN)\n",
         "KBUILD_CFLAGS += -Wframe-larger-than=$(CONFIG_FRAME_WARN)\n"
         "# op13 perf: external modules' frames (tools/perf_tune.py)\n"
         "ifneq ($(KBUILD_EXTMOD),)\nKBUILD_CFLAGS += -Wframe-larger-than=3072\nendif\n",
         done="# op13 perf: external modules' frames")
    # 无消费方（无 MODVERSIONS 且无模块 BTF）时不为外部模块生成 DWARF：最终也会被 strip
    edit("scripts/Makefile.debug", "KBUILD_CFLAGS\t+= $(DEBUG_CFLAGS)\n",
         "# op13 perf: no DWARF for external modules nothing reads it from (tools/perf_tune.py)\n"
         "ifneq ($(if $(KBUILD_EXTMOD),,1)$(CONFIG_MODVERSIONS)$(CONFIG_DEBUG_INFO_BTF_MODULES),)\n"
         "KBUILD_CFLAGS += $(DEBUG_CFLAGS)\nendif\n", done="# op13 perf: no DWARF")
    # 16 字节函数对齐（FUNCTION_ALIGNMENT 16，见 perf/gki.conf），含汇编实现
    edit("arch/arm64/Kconfig", "\tselect FUNCTION_ALIGNMENT_4B\n",
         "\tselect FUNCTION_ALIGNMENT_4B\n\tselect FUNCTION_ALIGNMENT_16B\t# op13 perf\n")
    edit("arch/arm64/lib/clear_page.S", "SYM_FUNC_START(__pi_clear_page)", "\t.p2align 4\nSYM_FUNC_START(__pi_clear_page)")


def autofdo():
    # AutoFDO（perf/kernel.afdo，scripts/build_gki.sh）：禁用机器函数拆分 —— LLVM 22 跳转到
    # 拆分出的冷代码段时缺少 BTI landing pad
    for old in ("  CFLAGS_AUTOFDO_CLANG += -fsplit-machine-functions\n",
                "  RUSTFLAGS_AUTOFDO_CLANG += -Cllvm-args=-split-machine-functions\n",
                "  KBUILD_LDFLAGS += $(call ld-option,-plugin-opt=-function-splitting=all,-plugin-opt=-split-machine-functions)\n"):
        edit("scripts/Makefile.autofdo", old, "  # op13 perf: no machine-function splitting (BTI)\n" + "#" + old.lstrip(),
             done="#" + old.lstrip())


def lz4():
    dst = os.path.join(C, "lib/lz4/lz4armv8/lz4armv8.S")
    src = os.path.join(PERF, "lz4armv8.S")
    if not os.path.exists(dst) or open(dst, "rb").read() != open(src, "rb").read():
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        changed.append("lib/lz4/lz4armv8/lz4armv8.S")
    t = read("lib/lz4/Makefile")
    if "lz4armv8/lz4armv8.o" not in t:
        write("lib/lz4/Makefile", t + "\n# op13 perf: NEON decompression (tools/perf_tune.py)\n"
              "ifeq ($(CONFIG_ARM64)$(CONFIG_KERNEL_MODE_NEON),yy)\n"
              "obj-$(CONFIG_LZ4_DECOMPRESS) += lz4armv8/lz4armv8.o\nendif\n")
    rel = "lib/lz4/lz4_decompress.c"
    edit(rel, "#include <linux/unaligned.h>\n",
         "#include <linux/unaligned.h>\n"
         "#if defined(CONFIG_ARM64) && defined(CONFIG_KERNEL_MODE_NEON) && !defined(STATIC)\n"
         "#include <asm/simd.h>\t/* op13 perf: NEON decompression (tools/perf_tune.py) */\n"
         "asmlinkage int _lz4_decompress_asm(u8 **dst_ptr, u8 *dst_begin, u8 *dst_end,\n"
         "\t\t\t\t   const u8 **src_ptr, const u8 *src_end, bool dip);\n"
         "#endif\n", done="_lz4_decompress_asm(u8 **dst_ptr")
    # 仅在整块解压到与输入不重叠的独立缓冲区时走 NEON 路径：EROFS 会原地解压
    # （输入输出重叠），且汇编实现会在边界外多拷贝 63 字节
    edit(rel, "\tif ((endOnInput) && unlikely(srcSize == 0))\n\t\treturn -1;\n",
         "\tif ((endOnInput) && unlikely(srcSize == 0))\n\t\treturn -1;\n"
         "\n#if defined(CONFIG_ARM64) && defined(CONFIG_KERNEL_MODE_NEON) && !defined(STATIC)\n"
         "\tif (endOnInput == endOnInputSize && dict == noDict &&\n"
         "\t    outputSize > 128 && srcSize > 128 &&\n"
         "\t    lowPrefix == (const BYTE *)dst &&\n"
         "\t    ((uintptr_t)ip >= (uintptr_t)oend || (uintptr_t)op >= (uintptr_t)iend) &&\n"
         "\t    may_use_simd()) {\n"
         "\t\tu8 *dst_ptr = op;\n\t\tconst u8 *src_ptr = ip;\n\t\tint asm_ret;\n\n"
         "\t\tscoped_ksimd()\n"
         "\t\t\tasm_ret = _lz4_decompress_asm(&dst_ptr, op, oend - 128,\n"
         "\t\t\t\t\t\t      &src_ptr, iend - 128, false);\n"
         "\t\tif (unlikely(asm_ret))\n\t\t\treturn -1;\n"
         "\t\tip = src_ptr;\n\t\top = dst_ptr;\n"
         "\t\tif (unlikely(ip == iend))\n\t\t\treturn (int)(((char *)op) - dst);\n"
         "\t\tif (unlikely(ip > iend || op > oend))\n\t\t\treturn -1;\n"
         "\t}\n#endif\n", done="asm_ret = _lz4_decompress_asm(")


def tunables():
    edit("fs/dcache.c", "static int sysctl_vfs_cache_pressure __read_mostly = 100;",
         "static int sysctl_vfs_cache_pressure __read_mostly = 50;\t/* op13 perf */")
    edit("fs/f2fs/gc.h", "#define DEF_GC_THREAD_URGENT_SLEEP_TIME\t500\t/* 500 ms */",
         "#define DEF_GC_THREAD_URGENT_SLEEP_TIME\t50\t/* 50 ms, op13 perf */")
    edit("fs/f2fs/segment.h", "#define DEF_MIN_FSYNC_BLOCKS\t8", "#define DEF_MIN_FSYNC_BLOCKS\t20\t/* op13 perf */")
    # f2fs：合并独立后台 GC 线程与前台 GC；在自适应读写挂载上启用 ATGC（按年龄阈值 GC），
    # 若挂载指定 mode=lfs 则重新关闭
    edit("fs/f2fs/super.c", "\tif (f2fs_sb_has_readonly(sbi))\n\t\tF2FS_OPTION(sbi).active_logs = NR_CURSEG_RO_TYPE;",
         "\tset_opt(sbi, GC_MERGE);\t/* op13 perf */\n"
         "\tif (f2fs_sb_has_readonly(sbi))\n\t\tF2FS_OPTION(sbi).active_logs = NR_CURSEG_RO_TYPE;")
    edit("fs/f2fs/super.c",
         "\tif (f2fs_sb_has_blkzoned(sbi))\n\t\tF2FS_OPTION(sbi).fs_mode = FS_MODE_LFS;\n"
         "\telse\n\t\tF2FS_OPTION(sbi).fs_mode = FS_MODE_ADAPTIVE;\n",
         "\tif (f2fs_sb_has_blkzoned(sbi)) {\n\t\tF2FS_OPTION(sbi).fs_mode = FS_MODE_LFS;\n\t} else {\n"
         "\t\tF2FS_OPTION(sbi).fs_mode = FS_MODE_ADAPTIVE;\n"
         "\t\tif (!remount && !f2fs_sb_has_readonly(sbi) && !f2fs_is_readonly(sbi))\n"
         "\t\t\tset_opt(sbi, ATGC);\t/* op13 perf */\n\t}\n")
    edit("fs/f2fs/super.c", "\tf2fs_apply_options(fc, sb);\n\n\terr = f2fs_sanity_check_options(sbi, false);\n",
         "\tf2fs_apply_options(fc, sb);\n\n"
         "\tif (F2FS_OPTION(sbi).fs_mode == FS_MODE_LFS)\n\t\tclear_opt(sbi, ATGC);\t/* op13 perf */\n\n"
         "\terr = f2fs_sanity_check_options(sbi, false);\n")
    for feat in ("NEXT_BUDDY", "LB_MIN"):
        edit("kernel/sched/features.h", f"SCHED_FEAT({feat}, false)", f"SCHED_FEAT({feat}, true)")
    # SELinux 访问向量缓存（AVC）：512 槽位 -> 32768
    t = read("security/selinux/avc.c")
    if not re.search(r"#define\s+AVC_CACHE_SLOTS\s+32768\b", t):
        for name in ("AVC_CACHE_SLOTS", "AVC_DEF_CACHE_THRESHOLD"):
            t, k = re.subn(r"(#define\s+%s\s+)\d+\b" % name, r"\g<1>32768", t)
            if k != 1:
                sys.exit(f"perf_tune: security/selinux/avc.c: {name} found {k} times")
        write("security/selinux/avc.c", t)
    # CPU 下线时无法迁移的 IRQ 在手机场景下无需作为告警输出
    edit("kernel/irq/cpuhotplug.c", 'pr_warn_ratelimited("IRQ%u: set affinity failed(%d).\\n",',
         'pr_debug_ratelimited("IRQ%u: set affinity failed(%d).\\n",')
    # 为 perf/gki.conf 关闭的选项补充 GKI select 依赖条件
    edit("init/Kconfig.gki", "\tselect HMM_MIRROR if (DRM)\n", "\tselect HMM_MIRROR if (DRM && MMU_NOTIFIER)\n")
    edit("init/Kconfig.gki", "        select CAN_RX_OFFLOAD\n", "        select CAN_RX_OFFLOAD if (CAN_DEV && CAN_NETLINK)\n")


def fault_retry():
    """Barry Song 的 "mm: reduce mmap_lock contention and improve page fault performance" v2
    （linux-mm，2026-04-30，评审中），取补丁 1、2、4、5（补丁 3 仅移动 folio_lock_or_retry()），
    按 walunt236/op13_kernel_6.18 移植到 6.18 的方式应用（88113c8，自 #56 起实机运行）。
    在 per-VMA 锁下发生缺页、仅因等待 I/O 而释放锁时，改为继续在 per-VMA 锁下重试
    （VM_FAULT_RETRY_VMA）而非回退到 mmap_lock；对锁正被短暂占用的 uptodate folio
    （并发安装 PTE）则不释放锁直接等待。作者在 8 GB 手机应用温启动测试中的实测数据：
    mmap_lock 读获取 -71%，读等待 -96%，写等待 -81%。VM_FAULT_RETRY_VMA 使用空闲位 0x008000；
    arm64 检查点位于厂商钩子 android_vh_arm64_do_page_fault_retry_vma_lock 之前（此处无模块注册该钩子）"""
    m = "\t/* op13 perf: retry under the per-VMA lock (tools/perf_tune.py) */\n"
    edit("include/linux/mm_types.h",
         "\tVM_FAULT_COMPLETED      = (__force vm_fault_t)0x004000,\n",
         "\tVM_FAULT_COMPLETED      = (__force vm_fault_t)0x004000,\n"
         "\tVM_FAULT_RETRY_VMA      = (__force vm_fault_t)0x008000,\t/* op13 perf (tools/perf_tune.py) */\n")
    edit("include/linux/mm_types.h",
         '\t{ VM_FAULT_COMPLETED,           "COMPLETED" },  \\\n',
         '\t{ VM_FAULT_COMPLETED,           "COMPLETED" },  \\\n'
         '\t{ VM_FAULT_RETRY_VMA,           "RETRY_VMA" },  \\\n')
    edit("arch/arm64/mm/fault.c",
         "\ttrace_android_vh_arm64_do_page_fault_retry_vma_lock(&vma_retry);\n",
         m + "\tif (fault & VM_FAULT_RETRY_VMA)\n\t\tgoto lock_vma;\n\n"
         "\ttrace_android_vh_arm64_do_page_fault_retry_vma_lock(&vma_retry);\n")
    uptodate = ("\t/*\n\t * op13 perf: an uptodate folio is most likely locked by a concurrent PTE\n"
                "\t * mapping, which is brief: wait for it without dropping the fault lock.\n\t */\n"
                "\tif (folio_test_uptodate(folio))\n\t\tvmf->flags &= ~FAULT_FLAG_ALLOW_RETRY;\n")
    # filemap_fault
    edit("mm/filemap.c", "\tbool mapping_locked = false;\n",
         "\tbool mapping_locked = false;\n\tbool retry_by_vma_lock = false;\t/* op13 perf (tools/perf_tune.py) */\n")
    edit("mm/filemap.c", "\tif (!lock_folio_maybe_drop_mmap(vmf, folio, &fpin))\n\t\tgoto out_retry;\n",
         uptodate + "\tif (!lock_folio_maybe_drop_mmap(vmf, folio, &fpin))\n\t\tgoto out_retry;\n")
    edit("mm/filemap.c", "\tif (fpin) {\n\t\tfolio_unlock(folio);\n\t\tgoto out_retry;\n\t}\n",
         "\tif (fpin) {\n\t\tfolio_unlock(folio);\n"
         "\t\tif (vmf->flags & FAULT_FLAG_VMA_LOCK)\t/* op13 perf: dropped only for the I/O */\n"
         "\t\t\tretry_by_vma_lock = true;\n\t\tgoto out_retry;\n\t}\n")
    edit("mm/filemap.c",
         "\t\trelease_fault_lock(vmf);\n\treturn ret | VM_FAULT_RETRY;\n}\nEXPORT_SYMBOL(filemap_fault);\n",
         "\t\trelease_fault_lock(vmf);\n"
         "\treturn ret | VM_FAULT_RETRY | (retry_by_vma_lock ? VM_FAULT_RETRY_VMA : 0);\n}\n"
         "EXPORT_SYMBOL(filemap_fault);\n")
    # do_swap_page
    edit("mm/memory.c", "vm_fault_t do_swap_page(struct vm_fault *vmf)\n{\n",
         "vm_fault_t do_swap_page(struct vm_fault *vmf)\n{\n"
         "\tbool retry_by_vma_lock = false;\t/* op13 perf (tools/perf_tune.py) */\n")
    edit("mm/memory.c",
         "\ttrace_android_vh_do_swap_page_folio_lock_check(folio, vmf);\n"
         "\tret |= folio_lock_or_retry(folio, vmf);\n\tif (ret & VM_FAULT_RETRY)\n\t\tgoto out_release;\n",
         "\ttrace_android_vh_do_swap_page_folio_lock_check(folio, vmf);\n" + uptodate +
         "\tret |= folio_lock_or_retry(folio, vmf);\n\tif (ret & VM_FAULT_RETRY) {\n"
         "\t\t/* op13 perf: the per-VMA lock was dropped only to wait for the folio */\n"
         "\t\tif (fault_flag_allow_retry_first(vmf->flags) &&\n"
         "\t\t    !(vmf->flags & FAULT_FLAG_RETRY_NOWAIT) &&\n"
         "\t\t    (vmf->flags & FAULT_FLAG_VMA_LOCK))\n"
         "\t\t\tretry_by_vma_lock = true;\n\t\tgoto out_release;\n\t}\n")
    edit("mm/memory.c",
         "\t\ttrace_android_vh_do_swap_page_done(entry);\n\t}\n\tif (si)\n\t\tput_swap_device(si);\n\treturn ret;\n}\n",
         "\t\ttrace_android_vh_do_swap_page_done(entry);\n\t}\n\tif (si)\n\t\tput_swap_device(si);\n"
         "\treturn ret | (retry_by_vma_lock ? VM_FAULT_RETRY_VMA : 0);\n}\n")


# ---- SLUB sheaves（walunt236，opt/common_fix.py）----
# 6.18 默认仅为 vma 与 maple_node 启用每 CPU sheaves；此处扩展至最繁忙的缓存（dentry、filp、
# skbuff_head_cache、anon_vma 及其 chain、zsmalloc 句柄、LSM 文件 blob、vmap_area、pid、
# radix-tree 节点），以绕过 slab freelist 批量分配/释放。启用 sheaf 的缓存不会合并，
# 且 slub_debug 会忽略该配置
def sheaves():
    edit("fs/file_table.c",
         "\t\t.freeptr_offset = offsetof(struct file, f_freeptr),\n"
         "\t};\n"
         "\n"
         '\tfilp_cachep = kmem_cache_create("filp", sizeof(struct file), &args,\n'
         "\t\t\t\tSLAB_HWCACHE_ALIGN | SLAB_PANIC |\n"
         "\t\t\t\tSLAB_ACCOUNT | SLAB_TYPESAFE_BY_RCU);\n"
         "\n"
         "\targs.freeptr_offset = offsetof(struct backing_file, bf_freeptr);\n",
         "\t\t.freeptr_offset = offsetof(struct file, f_freeptr),\n"
         "\t\t.sheaf_capacity = 32,\t/* op13 perf: sheaves for filp (tools/perf_tune.py) */\n"
         "\t};\n"
         "\n"
         '\tfilp_cachep = kmem_cache_create("filp", sizeof(struct file), &args,\n'
         "\t\t\t\tSLAB_HWCACHE_ALIGN | SLAB_PANIC |\n"
         "\t\t\t\tSLAB_ACCOUNT | SLAB_TYPESAFE_BY_RCU);\n"
         "\n"
         "\targs.freeptr_offset = offsetof(struct backing_file, bf_freeptr);\n"
         "\targs.sheaf_capacity = 0;\t/* op13 perf: bfilp stays default (tools/perf_tune.py) */\n")

    edit("fs/dcache.c",
         "\tdentry_cache = KMEM_CACHE_USERCOPY(dentry,\n"
         "\t\tSLAB_RECLAIM_ACCOUNT|SLAB_PANIC|SLAB_ACCOUNT,\n"
         "\t\td_shortname.string);\n",
         "\t/* op13 perf: sheaves for dentry (tools/perf_tune.py) */\n"
         "\tstruct kmem_cache_args args = {\n"
         "\t\t.align = __alignof__(struct dentry),\n"
         "\t\t.useroffset = offsetof(struct dentry, d_shortname.string),\n"
         "\t\t.usersize = sizeof_field(struct dentry, d_shortname.string),\n"
         "\t\t.sheaf_capacity = 32,\n"
         "\t};\n"
         "\n"
         '\tdentry_cache = kmem_cache_create("dentry", sizeof(struct dentry), &args,\n'
         "\t\tSLAB_RECLAIM_ACCOUNT|SLAB_PANIC|SLAB_ACCOUNT);\n")

    edit("net/core/skbuff.c",
         '\tnet_hotdata.skbuff_cache = kmem_cache_create_usercopy("skbuff_head_cache",\n'
         "\t\t\t\t\t      sizeof(struct sk_buff),\n"
         "\t\t\t\t\t      0,\n"
         "\t\t\t\t\t      SLAB_HWCACHE_ALIGN|SLAB_PANIC|\n"
         "\t\t\t\t\t\tFLAG_SKB_NO_MERGE,\n"
         "\t\t\t\t\t      offsetof(struct sk_buff, cb),\n"
         "\t\t\t\t\t      sizeof_field(struct sk_buff, cb),\n"
         "\t\t\t\t\t      NULL);\n",
         "\t/* op13 perf: sheaves for skbuff_head_cache (tools/perf_tune.py) */\n"
         "\tstruct kmem_cache_args args = {\n"
         "\t\t.useroffset = offsetof(struct sk_buff, cb),\n"
         "\t\t.usersize = sizeof_field(struct sk_buff, cb),\n"
         "\t\t.sheaf_capacity = 32,\n"
         "\t};\n"
         "\n"
         '\tnet_hotdata.skbuff_cache = kmem_cache_create("skbuff_head_cache",\n'
         "\t\t\t\t\t      sizeof(struct sk_buff),\n"
         "\t\t\t\t\t      &args,\n"
         "\t\t\t\t\t      SLAB_HWCACHE_ALIGN|SLAB_PANIC|\n"
         "\t\t\t\t\t\tFLAG_SKB_NO_MERGE);\n")

    edit("mm/rmap.c",
         "\tanon_vma_cachep = kmem_cache_create(\"anon_vma\", sizeof(struct anon_vma),\n"
         "\t\t\t0, SLAB_TYPESAFE_BY_RCU|SLAB_PANIC|SLAB_ACCOUNT,\n"
         "\t\t\tanon_vma_ctor);\n"
         "\tanon_vma_chain_cachep = KMEM_CACHE(anon_vma_chain,\n"
         "\t\t\tSLAB_PANIC|SLAB_ACCOUNT);\n",
         "\t/* op13 perf: sheaves for anon_vma / anon_vma_chain (tools/perf_tune.py) */\n"
         "\tstruct kmem_cache_args anon_vma_args = {\n"
         "\t\t.ctor = anon_vma_ctor,\n"
         "\t\t.sheaf_capacity = 32,\n"
         "\t};\n"
         "\tstruct kmem_cache_args anon_vma_chain_args = {\n"
         "\t\t.align = __alignof__(struct anon_vma_chain),\n"
         "\t\t.sheaf_capacity = 32,\n"
         "\t};\n"
         "\n"
         "\tanon_vma_cachep = kmem_cache_create(\"anon_vma\", sizeof(struct anon_vma),\n"
         "\t\t\t&anon_vma_args, SLAB_TYPESAFE_BY_RCU|SLAB_PANIC|SLAB_ACCOUNT);\n"
         "\tanon_vma_chain_cachep = kmem_cache_create(\"anon_vma_chain\",\n"
         "\t\t\tsizeof(struct anon_vma_chain), &anon_vma_chain_args,\n"
         "\t\t\tSLAB_PANIC|SLAB_ACCOUNT);\n")

    edit("mm/zsmalloc.c",
         "static int create_cache(struct zs_pool *pool)\n"
         "{\n"
         "\tchar *name;\n"
         "\n"
         "\tname = kasprintf(GFP_KERNEL, \"zs_handle-%s\", pool->name);\n"
         "\tif (!name)\n"
         "\t\treturn -ENOMEM;\n"
         "\tpool->handle_cachep = kmem_cache_create(name, ZS_HANDLE_SIZE,\n"
         "\t\t\t\t\t\t0, 0, NULL);\n",
         "static int create_cache(struct zs_pool *pool)\n"
         "{\n"
         "\tstruct kmem_cache_args zs_handle_args = {\n"
         "\t\t.sheaf_capacity = 32,\n"
         "\t};\n"
         "\tchar *name;\n"
         "\n"
         "\tname = kasprintf(GFP_KERNEL, \"zs_handle-%s\", pool->name);\n"
         "\tif (!name)\n"
         "\t\treturn -ENOMEM;\n"
         "\tpool->handle_cachep = kmem_cache_create(name, ZS_HANDLE_SIZE,\n"
         "\t\t\t\t\t\t&zs_handle_args, 0);\n")

    edit("security/security.c",
         "\t/*\n"
         "\t * Create any kmem_caches needed for blobs\n"
         "\t */\n"
         "\tif (blob_sizes.lbs_file)\n"
         "\t\tlsm_file_cache = kmem_cache_create(\"lsm_file_cache\",\n"
         "\t\t\t\t\t\t   blob_sizes.lbs_file, 0,\n"
         "\t\t\t\t\t\t   SLAB_PANIC, NULL);\n",
         "\t/*\n"
         "\t * Create any kmem_caches needed for blobs\n"
         "\t */\n"
         "\tif (blob_sizes.lbs_file) {\n"
         "\t\tstruct kmem_cache_args lsm_file_args = {\n"
         "\t\t\t.sheaf_capacity = 32,\n"
         "\t\t};\n"
         "\n"
         "\t\tlsm_file_cache = kmem_cache_create(\"lsm_file_cache\",\n"
         "\t\t\t\t\t\t   blob_sizes.lbs_file,\n"
         "\t\t\t\t\t\t   &lsm_file_args,\n"
         "\t\t\t\t\t\t   SLAB_PANIC);\n"
         "\t}\n")

    edit("mm/vmalloc.c",
         "void __init vmalloc_init(void)\n"
         "{\n"
         "\tstruct shrinker *vmap_node_shrinker;\n"
         "\tstruct vmap_area *va;\n"
         "\tstruct vmap_node *vn;\n"
         "\tstruct vm_struct *tmp;\n"
         "\tint i;\n"
         "\n"
         "\t/*\n"
         "\t * Create the cache for vmap_area objects.\n"
         "\t */\n"
         "\tvmap_area_cachep = KMEM_CACHE(vmap_area, SLAB_PANIC);\n",
         "void __init vmalloc_init(void)\n"
         "{\n"
         "\tstruct shrinker *vmap_node_shrinker;\n"
         "\tstruct vmap_area *va;\n"
         "\tstruct vmap_node *vn;\n"
         "\tstruct vm_struct *tmp;\n"
         "\tint i;\n"
         "\tstruct kmem_cache_args vmap_area_args = {\n"
         "\t\t.align = __alignof__(struct vmap_area),\n"
         "\t\t.sheaf_capacity = 32,\n"
         "\t};\n"
         "\n"
         "\t/*\n"
         "\t * Create the cache for vmap_area objects.\n"
         "\t */\n"
         "\tvmap_area_cachep = kmem_cache_create(\"vmap_area\",\n"
         "\t\t\t\t\t     sizeof(struct vmap_area),\n"
         "\t\t\t\t\t     &vmap_area_args, SLAB_PANIC);\n")

    edit("kernel/pid.c",
         "void __init pid_idr_init(void)\n"
         "{\n"
         "\t/* Verify no one has done anything silly: */\n"
         "\tBUILD_BUG_ON(PID_MAX_LIMIT >= PIDNS_ADDING);\n"
         "\n"
         "\t/* bump default and minimum pid_max based on number of cpus */\n"
         "\tinit_pid_ns.pid_max = min(pid_max_max, max_t(int, init_pid_ns.pid_max,\n"
         "\t\t\t\t  PIDS_PER_CPU_DEFAULT * num_possible_cpus()));\n"
         "\tpid_max_min = max_t(int, pid_max_min,\n"
         "\t\t\t\tPIDS_PER_CPU_MIN * num_possible_cpus());\n"
         "\tpr_info(\"pid_max: default: %u minimum: %u\\n\", init_pid_ns.pid_max, pid_max_min);\n"
         "\n"
         "\tidr_init(&init_pid_ns.idr);\n"
         "\n"
         "\tinit_pid_ns.pid_cachep = kmem_cache_create(\"pid\",\n"
         "\t\t\tstruct_size_t(struct pid, numbers, 1),\n"
         "\t\t\t__alignof__(struct pid),\n"
         "\t\t\tSLAB_HWCACHE_ALIGN | SLAB_PANIC | SLAB_ACCOUNT,\n"
         "\t\t\tNULL);\n",
         "void __init pid_idr_init(void)\n"
         "{\n"
         "\tstruct kmem_cache_args pid_args = {\n"
         "\t\t.align = __alignof__(struct pid),\n"
         "\t\t.sheaf_capacity = 32,\n"
         "\t};\n"
         "\n"
         "\t/* Verify no one has done anything silly: */\n"
         "\tBUILD_BUG_ON(PID_MAX_LIMIT >= PIDNS_ADDING);\n"
         "\n"
         "\t/* bump default and minimum pid_max based on number of cpus */\n"
         "\tinit_pid_ns.pid_max = min(pid_max_max, max_t(int, init_pid_ns.pid_max,\n"
         "\t\t\t\t  PIDS_PER_CPU_DEFAULT * num_possible_cpus()));\n"
         "\tpid_max_min = max_t(int, pid_max_min,\n"
         "\t\t\t\tPIDS_PER_CPU_MIN * num_possible_cpus());\n"
         "\tpr_info(\"pid_max: default: %u minimum: %u\\n\", init_pid_ns.pid_max, pid_max_min);\n"
         "\n"
         "\tidr_init(&init_pid_ns.idr);\n"
         "\n"
         "\tinit_pid_ns.pid_cachep = kmem_cache_create(\"pid\",\n"
         "\t\t\tstruct_size_t(struct pid, numbers, 1),\n"
         "\t\t\t&pid_args,\n"
         "\t\t\tSLAB_HWCACHE_ALIGN | SLAB_PANIC | SLAB_ACCOUNT);\n")

    edit("lib/radix-tree.c",
         "\tint ret;\n"
         "\n"
         "\tBUILD_BUG_ON(RADIX_TREE_MAX_TAGS + __GFP_BITS_SHIFT > 32);\n"
         "\tBUILD_BUG_ON(ROOT_IS_IDR & ~GFP_ZONEMASK);\n"
         "\tBUILD_BUG_ON(XA_CHUNK_SIZE > 255);\n"
         "\tradix_tree_node_cachep = kmem_cache_create(\"radix_tree_node\",\n"
         "\t\t\tsizeof(struct radix_tree_node), 0,\n"
         "\t\t\tSLAB_PANIC | SLAB_RECLAIM_ACCOUNT,\n"
         "\t\t\tradix_tree_node_ctor);\n",
         "\tint ret;\n"
         "\tstruct kmem_cache_args radix_tree_node_args = {\n"
         "\t\t.ctor = radix_tree_node_ctor,\n"
         "\t\t.sheaf_capacity = 16,\n"
         "\t};\n"
         "\n"
         "\tBUILD_BUG_ON(RADIX_TREE_MAX_TAGS + __GFP_BITS_SHIFT > 32);\n"
         "\tBUILD_BUG_ON(ROOT_IS_IDR & ~GFP_ZONEMASK);\n"
         "\tBUILD_BUG_ON(XA_CHUNK_SIZE > 255);\n"
         "\tradix_tree_node_cachep = kmem_cache_create(\"radix_tree_node\",\n"
         "\t\t\tsizeof(struct radix_tree_node),\n"
         "\t\t\t&radix_tree_node_args,\n"
         "\t\t\tSLAB_PANIC | SLAB_RECLAIM_ACCOUNT);\n")


# ---- BBML2（walunt236，opt/common_fix.py）----
# 在 rodata=full（Android 默认）下线性映射使用 4 KB 页，对 page cache、slab 与网络缓冲区造成
# TLB 压力。在支持 BBML2 且永不触发 TLB 冲突异常的 CPU 上，6.18 会用大块映射并在权限变化时
# 原地拆分。一加 13 所有 Oryon 核心均上报 ID_AA64MMFR2_EL1.BBM = 2；高通尚未正式声明
# “无冲突异常”，因此列表中的 Oryon 条目属于 walunt236 的实验性配置（启动加载约 600 个模块会
# 大量拆分映射，若有异常会立刻暴露）
def bbml2():
    edit("arch/arm64/kernel/cpufeature.c",
         "\t\tMIDR_ALL_VERSIONS(MIDR_AMPERE1A),\n\t\t{}\n\t};\n\n\t/* Does our cpu guarantee to never raise TLB conflict aborts? */\n",
         "\t\tMIDR_ALL_VERSIONS(MIDR_AMPERE1A),\n"
         "\t\tMIDR_ALL_VERSIONS(MIDR_QCOM_ORYON_X1),\t/* op13 perf: BBM=2 on all cores, no abort attestation (tools/perf_tune.py) */\n"
         "\t\t{}\n\t};\n\n\t/* Does our cpu guarantee to never raise TLB conflict aborts? */\n")


# ---- memcomp（walunt236 的 opt/memcomp；OP13_MEMCOMP=1，对应工作流 memcomp 输入）----
# 将回收的匿名页与 shmem 页压缩进 zsmalloc，并通过专用 swap entry 类型映射回内存，无需块设备，
# 用于替代 zram（perf/memcomp/gki.conf 会关闭 zram，env.sh 的 mods_drop 会剔除一加 zram 模块）。
# 该系列移植自 nakixii 至 6.18，集成 Android 厂商钩子、替代一加 zram_opt 的回收策略、LZ4 直通路径
# 与冷页 LZ4HC 重压缩。属实验性特性，默认关闭。遵循 walunt236 顺序：位于 fault_retry 之后、
# backports 之前
def memcomp():
    if os.environ.get("OP13_MEMCOMP", "0") != "1":
        return
    patches("memcomp")
    if "\nconfig MEMCOMP\n" not in read("mm/Kconfig"):
        sys.exit("perf_tune: memcomp: mm/Kconfig has no MEMCOMP")
    path("mm/memcomp.c")
    t = read("mm/Makefile")
    if "# op13 perf: memcomp -O3" not in t:
        write("mm/Makefile", t + ("" if t.endswith("\n") else "\n") + f"# op13 perf: memcomp -O3 (tools/perf_tune.py)\nCFLAGS_memcomp.o += {O3}\n")


# ---- 引导程序命令行覆盖处理（walunt236，opt/common_fix.py，e12d862）----
# 启用 CMDLINE_EXTEND 后 bootloader 参数会追加在 gki_defconfig 之后，而一加传入的两项参数会抵消
# 内核配置：nohugevmalloc（使 88 个 >=2 MB、总计约 805 MB 含 f2fs 52 MB 段表的 vmalloc 区域退回
# 4 KB 页）以及 stack_depot_disable=off（覆盖 gki_defconfig 的 =on，导致启动时从 memblock 划走
# 16 MB order-12 哈希表）。此处忽略前者，后者仅允许置为禁用
def bootloader_args():
    edit("mm/vmalloc.c",
         "static int __init set_nohugevmalloc(char *str)\n{\n\tvmap_allow_huge = false;\n\treturn 0;\n}\n",
         "static int __init set_nohugevmalloc(char *str)\n{\n"
         "\t/* op13 perf: the bootloader's nohugevmalloc ignored (tools/perf_tune.py) */\n"
         "\tpr_info(\"vmalloc: ignoring nohugevmalloc (vmap_allow_huge=%d)\\n\", vmap_allow_huge);\n"
         "\treturn 0;\n}\n")
    edit("lib/stackdepot.c",
         "static int __init disable_stack_depot(char *str)\n{\n\treturn kstrtobool(str, &stack_depot_disabled);\n}\n",
         "static int __init disable_stack_depot(char *str)\n{\n"
         "\t/* op13 perf: =on only; the bootloader's later =off ignored (tools/perf_tune.py) */\n"
         "\tbool val;\n\tint ret = kstrtobool(str, &val);\n\n"
         "\tif (!ret && val)\n\t\tstack_depot_disabled = true;\n\treturn ret;\n}\n")


# ---- 将热点代码段对齐到 2 MB 边界（walunt236，opt/common_fix.py，63d87b8 及 f622e2f）----
# AutoFDO 会将热点函数放入 .text.hot；使其起始于 2 MB（PMD 块）边界可与 .text.unlikely 隔离开，
# 让热点代码尽量集中在最少的 2 MB iTLB 块中。Image 最多增加 2 MB 全零填充（压缩后几乎不占体积）
def hot_text():
    edit("include/asm-generic/vmlinux.lds.h",
         "\t\tTEXT_UNLIKELY\t\t\t\t\t\t\\\n\t\t. = ALIGN(PAGE_SIZE);\t\t\t\t\t\\\n\t\tTEXT_HOT\t\t\t\t\t\t\\\n",
         "\t\tTEXT_UNLIKELY\t\t\t\t\t\t\\\n\t\t. = ALIGN(SZ_2M);\t/* op13 perf: 2 MB, a PMD block (tools/perf_tune.py) */\t\\\n\t\tTEXT_HOT\t\t\t\t\t\t\\\n")


# ---- 将 binder 调试输出移出热路径（walunt236，opt/common_fix.py，2959916）----
# binder_debug() 是非内联变参函数，binder_ioctl 与 binder_transaction 每次事务都会调用它仅为了
# 检查调试掩码；此处将掩码判断前移到调用点（宏），输出保留在 noinline 慢路径，并为
# binder_alloc_debug 的判断加上 unlikely()
def binder_debug():
    edit("drivers/android/binder.c",
         "static __printf(2, 3) void binder_debug(int mask, const char *format, ...)\n{\n",
         "static noinline __printf(2, 3) void __binder_debug(int mask, const char *format, ...)\n{\n")
    edit("drivers/android/binder.c",
         "\t\tpr_info_ratelimited(\"%pV\", &vaf);\n\t\tva_end(args);\n\t}\n}\n",
         "\t\tpr_info_ratelimited(\"%pV\", &vaf);\n\t\tva_end(args);\n\t}\n}\n\n"
         "/* op13 perf: the mask test at the call sites, the message out of line (tools/perf_tune.py) */\n"
         "#define binder_debug(mask, x...) \\\n"
         "\tdo { \\\n"
         "\t\tif (unlikely(binder_debug_mask & (mask))) \\\n"
         "\t\t\t__binder_debug(mask, x); \\\n"
         "\t} while (0)\n")
    edit("drivers/android/binder_alloc.c",
         "\t\tif (binder_alloc_debug_mask & mask) \\\n",
         "\t\tif (unlikely(binder_alloc_debug_mask & (mask))) \\\n")


def main(argv):
    global C, PERF
    strict_gki = ("--strict-gki" in argv[3:]) or (os.environ.get("OP13_STRICT_GKI") == "1")
    perf_def = os.environ.get("OP13_PERF", "1")
    en_bbr3 = os.environ.get("OP13_BBR3", perf_def) == "1"
    en_adios = os.environ.get("OP13_ADIOS", perf_def) == "1"
    en_autofdo = os.environ.get("OP13_AUTOFDO", perf_def) == "1"
    en_backports = os.environ.get("OP13_BACKPORTS", perf_def) == "1"
    en_memcomp = os.environ.get("OP13_MEMCOMP", "0") == "1"

    C, PERF = os.path.abspath(argv[1]), os.path.abspath(argv[2])
    skip = set(STRICT_GKI_SKIP_PATCHES) if strict_gki else set()
    if not en_adios:
        skip.add("0001-adios.patch")
    if not en_bbr3:
        skip.add("0002-bbr3.patch")
        # 0010 AccECN 回移依赖 0002-bbr3.patch 的上下文
        skip.add("0010-net-tcp-accecn-7.0-completion-and-unlock.patch")

    if en_adios or (en_bbr3 and not strict_gki):
        patches("patches", skip=skip)
    if en_bbr3 and strict_gki:
        strict_bbr3()
    if en_autofdo:
        codegen()
        autofdo()
        lz4()
    if en_backports:
        tunables()
        if not strict_gki:
            fault_retry()
    if en_memcomp:
        memcomp()
    if en_backports:
        patches("backports", skip=skip)
        sheaves()
        bbml2()
        bootloader_args()
    if en_autofdo:
        hot_text()
    if en_backports:
        binder_debug()
    flags = []
    if strict_gki:
        flags.append("strict-gki")
    for k, on in (("bbr3", en_bbr3), ("adios", en_adios), ("autofdo", en_autofdo), ("backports", en_backports), ("memcomp", en_memcomp)):
        if on:
            flags.append(k)
    mode = f" [{','.join(flags)}]" if flags else ""
    print(f"perf_tune{mode}: {len(changed)} changes" + (f" ({', '.join(sorted(set(changed)))})" if changed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
