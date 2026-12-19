#!/usr/bin/env python3
"""perf_tune.py <kernel src> <perf dir>: the performance tuning's source changes to ACK 6.18, run by
tools/prep_common.sh with OP13_PERF=1 (its configuration: perf/gki.conf, tools/config_gki.sh).
From walunt236/op13_kernel_6.18 (opt/apply_inject.py), on 6.18.67:

- ADIOS (I/O scheduler) and BBRv3 (TCP congestion control), and later kernels' fast paths backported
  to 6.18.67 (folio_zero_user, CONT_PTE vmap, MGLRU, page freeing, pipe, poll, pid, namei, file locks,
  bio cache, zs_free, AccECN), perf/patches and perf/backports
- memcomp in place of zram (OP13_MEMCOMP=1; experimental), perf/memcomp
- SLUB per-CPU sheaves for the hot caches, and Oryon as BBML2 without TLB conflict aborts
- code generation for the OnePlus 13's Oryon cores (-mcpu=oryon-1), -O3 on the hot
  paths of the kernel and of 17 vendor modules, 16-byte function alignment, AutoFDO without
  machine-function splitting (not the fork's ThinLTO: GitHub's runner ran out of memory linking it)
- LZ4 decompression with NEON (EROFS, zram), perf/lz4armv8.S
- f2fs (background GC merged, ATGC, urgent GC every 50 ms, fsync threshold), dentry cache pressure,
  NEXT_BUDDY/LB_MIN, a larger SELinux AVC cache

Each change is checked against its anchor (exactly one hit) and skipped once made. Idempotent."""

import os
import re
import shutil
import subprocess
import sys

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
    """old -> new in rel, once; skipped when `done` (default: new) is already there"""
    t = read(rel)
    if (done or new) in t:
        return
    if t.count(old) != 1:
        sys.exit(f"perf_tune: {rel}: anchor found {t.count(old)} times: {old[:70]!r}")
    write(rel, t.replace(old, new, 1))


def clang_takes(*flags):
    """the compiler on PATH (scripts/env.sh's) accepts these flags"""
    r = subprocess.run(["clang", "--target=aarch64-linux-gnu", "-x", "c", "-c", "-", "-o", os.devnull, *flags],
                       input=b"int f(int a) { return a + 1; }\n", capture_output=True)
    return r.returncode == 0


# ---- ADIOS and BBRv3 (perf/patches); later kernels' fast paths (perf/backports); memcomp ----
def patches(d):
    for p in sorted(os.listdir(os.path.join(PERF, d))):
        if not p.endswith(".patch"):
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


# ---- code generation ----
POLLY = "-mllvm -polly -mllvm -polly-vectorizer=stripmine"
O3 = "-O3 -mno-global-merge"	# LLVM's GlobalMerge at -O3 breaks the per-CPU variables' BTF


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
        # Some distributions package Polly as a separate LLVM pass plugin.
        resource = subprocess.check_output(["clang", "-print-resource-dir"], text=True).strip()
        plugin = os.path.realpath(os.path.join(resource, "../../LLVMPolly.so"))
        flag = f"-fpass-plugin={plugin}"
        if os.path.isfile(plugin) and clang_takes("-O3", flag, *POLLY.split()):
            polly = f"{flag} {POLLY}"
    if polly:
        print(f"perf_tune: Polly enabled: {polly}")
    else:
        print("perf_tune: the compiler has no Polly: its loop optimisations left out")
    # arch/arm64/Makefile: for the kernel and every module built against it
    edit("arch/arm64/Makefile", "CC_FLAGS_NO_FPU\t:= -mgeneral-regs-only\n",
         "CC_FLAGS_NO_FPU\t:= -mgeneral-regs-only\n# op13 perf: Oryon (tools/perf_tune.py)\n"
         f"KBUILD_CFLAGS += {tune}\n", done="# op13 perf: Oryon")

    # -O3 on the hot paths (per object, or the whole directory)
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
            # Refresh only our generated flags when switching toolchains.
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
    # lib/lz4 has its own -O3
    edit("lib/lz4/Makefile", "ccflags-y += -O3\n", f"ccflags-y += {O3}\n")

    # 17 hot vendor modules at -O3 (Makefile.lib's c_flags, by module name)
    hot = ("sched_walt msm_kgsl msm_drm ipam oplus_bsp_hybridswap_zram qca_cld3_peach_v2 rmnet_core "
           "rmnet_perf rmnet_shs rmnet_offload gsim ipanetm oplus_bsp_synaptics_tcm2 oplus_locking_strategy "
           "oplus_binder_strategy sched_penalty qrtr")
    edit("scripts/Makefile.lib", "\t\t $(basename_flags) $(modname_flags)\n",
         "\t\t $(basename_flags) $(modname_flags)\n# op13 perf: hot vendor modules at -O3 (tools/perf_tune.py)\n"
         f"OP13_HOT_MODS := {hot}\n"
         f"c_flags += $(if $(and $(part-of-module),$(filter $(OP13_HOT_MODS),$(call name-fix-token,$(modname)))),{O3})\n",
         done="# op13 perf: hot vendor modules")
    # inlining at -O3 grows some vendor functions' frames past 2 KB (camera_extension,
    # qca_cld3_peach_v2): 3 KB for modules built outside the tree (16 KB stacks); the kernel's stays
    edit("scripts/Makefile.extrawarn", "KBUILD_CFLAGS += -Wframe-larger-than=$(CONFIG_FRAME_WARN)\n",
         "KBUILD_CFLAGS += -Wframe-larger-than=$(CONFIG_FRAME_WARN)\n"
         "# op13 perf: external modules' frames (tools/perf_tune.py)\n"
         "ifneq ($(KBUILD_EXTMOD),)\nKBUILD_CFLAGS += -Wframe-larger-than=3072\nendif\n",
         done="# op13 perf: external modules' frames")
    # no DWARF for external modules when nothing reads it (no MODVERSIONS, no module BTF): stripped anyway
    edit("scripts/Makefile.debug", "KBUILD_CFLAGS\t+= $(DEBUG_CFLAGS)\n",
         "# op13 perf: no DWARF for external modules nothing reads it from (tools/perf_tune.py)\n"
         "ifneq ($(if $(KBUILD_EXTMOD),,1)$(CONFIG_MODVERSIONS)$(CONFIG_DEBUG_INFO_BTF_MODULES),)\n"
         "KBUILD_CFLAGS += $(DEBUG_CFLAGS)\nendif\n", done="# op13 perf: no DWARF")
    # 16-byte function alignment (FUNCTION_ALIGNMENT 16, perf/gki.conf), assembly included
    edit("arch/arm64/Kconfig", "\tselect FUNCTION_ALIGNMENT_4B\n",
         "\tselect FUNCTION_ALIGNMENT_4B\n\tselect FUNCTION_ALIGNMENT_16B\t# op13 perf\n")
    edit("arch/arm64/lib/clear_page.S", "SYM_FUNC_START(__pi_clear_page)", "\t.p2align 4\nSYM_FUNC_START(__pi_clear_page)")


def autofdo():
    # AutoFDO (perf/kernel.afdo, scripts/build_gki.sh): no machine-function splitting -- LLVM 22 jumps
    # into the split-off cold parts without a BTI landing pad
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
    # the NEON path for whole blocks into a buffer apart from the input only: EROFS decompresses in
    # place (input and output overlapping), and the assembly copies 63 bytes past its margin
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
    # f2fs: background GC in its own thread merged with the foreground one; ATGC (age-threshold GC)
    # on adaptive read-write mounts, cleared again when the mount asks for mode=lfs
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
    # SELinux's access vector cache: 512 slots -> 32768
    t = read("security/selinux/avc.c")
    if not re.search(r"#define\s+AVC_CACHE_SLOTS\s+32768\b", t):
        for name in ("AVC_CACHE_SLOTS", "AVC_DEF_CACHE_THRESHOLD"):
            t, k = re.subn(r"(#define\s+%s\s+)\d+\b" % name, r"\g<1>32768", t)
            if k != 1:
                sys.exit(f"perf_tune: security/selinux/avc.c: {name} found {k} times")
        write("security/selinux/avc.c", t)
    # a CPU going offline: an IRQ that cannot move is not a warning on a phone
    edit("kernel/irq/cpuhotplug.c", 'pr_warn_ratelimited("IRQ%u: set affinity failed(%d).\\n",',
         'pr_debug_ratelimited("IRQ%u: set affinity failed(%d).\\n",')
    # GKI's selects of what perf/gki.conf switches off
    edit("init/Kconfig.gki", "\tselect HMM_MIRROR if (DRM)\n", "\tselect HMM_MIRROR if (DRM && MMU_NOTIFIER)\n")
    edit("init/Kconfig.gki", "        select CAN_RX_OFFLOAD\n", "        select CAN_RX_OFFLOAD if (CAN_DEV && CAN_NETLINK)\n")


def fault_retry():
    """Barry Song's "mm: reduce mmap_lock contention and improve page fault performance" v2
    (linux-mm, 2026-04-30, under review), patches 1, 2, 4 and 5 (3 only moves folio_lock_or_retry()),
    as walunt236/op13_kernel_6.18 ported it to 6.18 (88113c8, on his phone from his run #56 on).
    A fault under the per-VMA lock that drops it only to wait for I/O retries under the per-VMA lock
    again (VM_FAULT_RETRY_VMA) instead of falling back to mmap_lock, and an uptodate folio whose lock
    is busy (a concurrent PTE installation, brief) is waited for without dropping the lock. The
    author's numbers, an app's warm start on an 8 GB phone: mmap_lock read acquisitions -71%, read
    wait -96%, write wait -81%. VM_FAULT_RETRY_VMA takes the free 0x008000; arm64's check sits before
    the vendor hook android_vh_arm64_do_page_fault_retry_vma_lock (no module here registers it)"""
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


# ---- SLUB sheaves (walunt236, opt/common_fix.py) ----
# 6.18 gives only vma and maple_node per-CPU sheaves; the busiest caches get them too (dentry, filp,
# skbuff_head_cache, anon_vma and its chains, zsmalloc's handles, LSM file blobs, vmap_area, pid,
# radix-tree nodes): batched frees and allocations past the slab freelists. A sheaf cache is never
# merged, and slub_debug ignores the setting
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


# ---- BBML2 (walunt236, opt/common_fix.py) ----
# With rodata=full (Android's default) the linear map is 4 KB pages: TLB pressure on page cache, slab
# and network buffers. On CPUs with BBML2 that never raise TLB conflict aborts, 6.18 maps it with
# blocks and splits them in place when permissions change. Every one of the OnePlus 13's Oryon cores
# reports ID_AA64MMFR2_EL1.BBM = 2; Qualcomm has not attested "no conflict aborts", so the list's
# Oryon entry is walunt236's experiment (boot, loading ~600 modules, splits the map a lot: it
# would show there)
def bbml2():
    edit("arch/arm64/kernel/cpufeature.c",
         "\t\tMIDR_ALL_VERSIONS(MIDR_AMPERE1A),\n\t\t{}\n\t};\n\n\t/* Does our cpu guarantee to never raise TLB conflict aborts? */\n",
         "\t\tMIDR_ALL_VERSIONS(MIDR_AMPERE1A),\n"
         "\t\tMIDR_ALL_VERSIONS(MIDR_QCOM_ORYON_X1),\t/* op13 perf: BBM=2 on all cores, no abort attestation (tools/perf_tune.py) */\n"
         "\t\t{}\n\t};\n\n\t/* Does our cpu guarantee to never raise TLB conflict aborts? */\n")


# ---- memcomp (walunt236's opt/memcomp; OP13_MEMCOMP=1, the workflow's memcomp input) ----
# Reclaimed anonymous and shmem pages compressed into zsmalloc and mapped back through a swap entry
# type of their own, with no block device: in place of zram (perf/memcomp/gki.conf turns zram off,
# env.sh's mods_drop leaves out OnePlus' zram modules). nakixii's series ported to 6.18 with Android's
# vendor hooks, a reclaim policy in place of OnePlus' zram_opt, a direct LZ4 path and cold-page LZ4HC
# recompression. Experimental: off unless asked for. In walunt236's order: after the fault retry,
# before the backports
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


# ---- the bootloader's command-line overrides (walunt236, opt/common_fix.py, e12d862) ----
# With CMDLINE_EXTEND the bootloader's arguments come after gki_defconfig's, and OnePlus' bring two that
# undo the kernel's: nohugevmalloc (88 vmalloc areas of 2 MB or more, ~805 MB with f2fs' 52 MB segment
# tables, back on 4 KB pages) and stack_depot_disable=off (gki_defconfig's =on turned back: a 16 MB
# order-12 hash table taken from memblock at boot). The first is ignored, the second can only disable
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


# ---- hot text on a 2 MB boundary (walunt236, opt/common_fix.py, 63d87b8 then f622e2f) ----
# AutoFDO puts hot functions in .text.hot; starting it on a 2 MB (PMD block) boundary keeps it out of
# .text.unlikely's block, so the hot code sits in as few 2 MB iTLB blocks as it can. At most 2 MB of
# padding in the Image (zeros: next to nothing compressed)
def hot_text():
    edit("include/asm-generic/vmlinux.lds.h",
         "\t\tTEXT_UNLIKELY\t\t\t\t\t\t\\\n\t\t. = ALIGN(PAGE_SIZE);\t\t\t\t\t\\\n\t\tTEXT_HOT\t\t\t\t\t\t\\\n",
         "\t\tTEXT_UNLIKELY\t\t\t\t\t\t\\\n\t\t. = ALIGN(SZ_2M);\t/* op13 perf: 2 MB, a PMD block (tools/perf_tune.py) */\t\\\n\t\tTEXT_HOT\t\t\t\t\t\t\\\n")


# ---- binder's debug messages off the hot path (walunt236, opt/common_fix.py, 2959916) ----
# binder_debug() is an out-of-line varargs function that binder_ioctl and binder_transaction call on
# every transaction only for it to test the debug mask; the test moves to the call sites (a macro),
# the message to a noinline slow path. binder_alloc_debug's test gets unlikely()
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
    C, PERF = os.path.abspath(argv[1]), os.path.abspath(argv[2])
    patches("patches")
    codegen()
    autofdo()
    lz4()
    tunables()
    fault_retry()
    memcomp()
    patches("backports")
    sheaves()
    bbml2()
    bootloader_args()
    hot_text()
    binder_debug()
    print(f"perf_tune: {len(changed)} changes" + (f" ({', '.join(sorted(set(changed)))})" if changed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
