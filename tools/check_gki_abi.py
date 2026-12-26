#!/usr/bin/env python3
"""宿主机侧 GKI 6.18 ABI 一致性校验工具。

通过数学比对验证 Google 官方 android17-6.18 gki_defconfig 与本项目
tools/config_gki.sh 配置之间的零字节结构体布局漂移及 KMI/安全加固配置一致性
（也可直接通过 pahole 对比两个已编译的 vmlinux 镜像）。

运行模式：
  1. --compare-configs（默认）：
     在临时构建目录中分别配置纯净 gki_defconfig（ref）与 tools/config_gki.sh（target），
     各自编译轻量 DWARF 探针目标文件（abi_probe.o），并通过 pahole 比对全部 18 个关键
     内核结构体，同时校验 20 项必需的 KSU/GKI ABI 配置及 ksud KMI release 字符串。

  2. --vmlinux-ref <path> --vmlinux-target <path>：
     直接通过 pahole 比对两个 vmlinux 二进制中的 18 个关键内核结构体
     （可选配合 --config-ref / --config-target 检查配置项）。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_COMMON = ROOT / "src/common"
DEFAULT_CONFIG_SCRIPT = ROOT / "tools/config_gki.sh"
DEFAULT_ABI_STG = DEFAULT_COMMON / "gki/aarch64/abi.stg"
DEFAULT_SYMVERS = ROOT / "out/gki/Module.symvers"
EXPECTED_GOOGLE_MODULE_LAYOUT_CRC = 0xEE9C6AA0

CRITICAL_STRUCTS: Tuple[str, ...] = (
    "thread_info",
    "task_struct",
    "cred",
    "nsproxy",
    "fs_struct",
    "files_struct",
    "mm_struct",
    "inode",
    "file",
    "dentry",
    "super_block",
    "cgroup",
    "css_set",
    "mem_cgroup",
    "seccomp",
    "linux_binprm",
    "pt_regs",
    "selinux_state",
)

# OP13_STRICT_GKI=1（--strict）额外校验的块层/网络/管道关键结构体（直接对照 abi.stg）
STRICT_EXTRA_STRUCTS: Tuple[str, ...] = (
    "io_context",
    "request",
    "inet_connection_sock",
    "sk_psock",
    "netns_mib",
    "rate_sample",
    "tcp_bbr_info",
    "pipe_inode_info",
)

ALL_STRICT_STRUCTS: Tuple[str, ...] = CRITICAL_STRUCTS + STRICT_EXTRA_STRUCTS

REQUIRED_ABI_CONFIGS: Tuple[str, ...] = (
    "CONFIG_SHADOW_CALL_STACK",
    "CONFIG_CFI",
    "CONFIG_HARDENED_USERCOPY",
    "CONFIG_FORTIFY_SOURCE",
    "CONFIG_LIST_HARDENED",
    "CONFIG_UBSAN",
    "CONFIG_UBSAN_TRAP",
    "CONFIG_BUG_ON_DATA_CORRUPTION",
    "CONFIG_STACKPROTECTOR_STRONG",
    "CONFIG_PREEMPT",
    "CONFIG_PREEMPT_LAZY",
    "CONFIG_SCHED_PROXY_EXEC",
    "CONFIG_SCHED_CLASS_EXT",
    "CONFIG_EXT_GROUP_SCHED",
    "CONFIG_MEMCG",
    "CONFIG_MEMCG_V1",
    "CONFIG_BLK_CGROUP_IOCOST",
    "CONFIG_CGROUP_PIDS",
    "CONFIG_CFS_BANDWIDTH",
    "CONFIG_FS_POSIX_ACL",
)

# OP13_STRICT_GKI=1 额外要求与 Google 官方 gki_defconfig 完全一致的配置项
STRICT_ABI_CONFIGS: Tuple[str, ...] = (
    "CONFIG_IOSCHED_BFQ",
    "CONFIG_BLK_ICQ",
    "CONFIG_BLK_WBT",
    "CONFIG_BPF_STREAM_PARSER",
    "CONFIG_TLS",
    "CONFIG_DAMON",
    "CONFIG_RCU_LAZY_DEFAULT_OFF",
    "CONFIG_KFENCE_SAMPLE_INTERVAL",
    "CONFIG_MODULE_SIG_SHA1",
    "CONFIG_MODULE_SIG_HASH",
    "CONFIG_USB4",
    "CONFIG_ARM_ARCH_TIMER_OOL_WORKAROUND",
    "CONFIG_HWMON",
    "CONFIG_NVME_HWMON",
    "CONFIG_THERMAL_HWMON",
    "CONFIG_CORESIGHT",
    "CONFIG_CORESIGHT_SOURCE_ETM4X",
    "CONFIG_CORESIGHT_TRBE",
    "CONFIG_CORESIGHT_LINKS_AND_SINKS",
    "CONFIG_ARM64_ERRATUM_1902691",
    "CONFIG_ARM64_ERRATUM_2038923",
    "CONFIG_ARM64_ERRATUM_2064142",
    "CONFIG_ARM64_ERRATUM_2119858",
    "CONFIG_ARM64_ERRATUM_2139208",
    "CONFIG_ARM64_ERRATUM_2224489",
    "CONFIG_ARM64_ERRATUM_2253138",
    "CONFIG_ARM64_WORKAROUND_TRBE_OVERWRITE_FILL_MODE",
    "CONFIG_ARM64_WORKAROUND_TRBE_WRITE_OUT_OF_RANGE",
    "CONFIG_NET_VENDOR_CAVIUM",
    "CONFIG_NET_VENDOR_HISILICON",
    "CONFIG_NET_VENDOR_SOCIONEXT",
)

# 仅用于非严格模式（OP13_STRICT_GKI=0）下的诊断白名单：该模式下关闭 CONFIG_HWMON / CONFIG_CORESIGHT
# 由高通厂商 hwmon.ko 与 coresight*.ko 接管；严格模式（--strict / OP13_STRICT_GKI=1）要求白名单为空、
# 全部 10,113 项 abi.stg 符号 0 缺失且 0 不一致。
SOC_DELEGATED_MISSING_ALLOWLIST = frozenset(
    {
        "coresight_alloc_device_name",
        "coresight_barrier_pkt",
        "coresight_claim_device",
        "coresight_claim_device_unlocked",
        "coresight_clear_self_claim_tag",
        "coresight_disable_sysfs",
        "coresight_disclaim_device",
        "coresight_disclaim_device_unlocked",
        "coresight_enable_sysfs",
        "coresight_find_input_type",
        "coresight_find_output_type",
        "coresight_get_enable_clocks",
        "coresight_get_platform_data",
        "coresight_get_static_trace_id",
        "coresight_init_driver",
        "coresight_register",
        "coresight_remove_driver",
        "coresight_simple_show32",
        "coresight_simple_show_pair",
        "coresight_timeout",
        "coresight_trace_id_get_static_system_id",
        "coresight_trace_id_get_system_id",
        "coresight_trace_id_put_system_id",
        "coresight_unregister",
        "devm_hwmon_device_register_with_groups",
        "devm_hwmon_device_register_with_info",
        "devm_thermal_add_hwmon_sysfs",
    }
)

# 官方 ksud KMI 正则（KernelSU userspace/ksud）
KSUD_KMI_RE = re.compile(r"(\d+\.\d+)(?:\S+)?(android\d+)(?:-(\d+))?")

ABI_PROBE_C = r"""// SPDX-License-Identifier: GPL-2.0
/* Host-side GKI 6.18 ABI struct layout probe (DWARF type anchor only). */
#include <linux/thread_info.h>
#include <linux/sched.h>
#include <linux/cred.h>
#include <linux/nsproxy.h>
#include <linux/fs_struct.h>
#include <linux/fdtable.h>
#include <linux/mm_types.h>
#include <linux/fs.h>
#include <linux/dcache.h>
#include <linux/cgroup.h>
#include <linux/memcontrol.h>
#include <linux/seccomp.h>
#include <linux/binfmts.h>
#include <linux/iocontext.h>
#include <linux/blk-mq.h>
#include <linux/skmsg.h>
#include <linux/pipe_fs_i.h>
#include <net/inet_connection_sock.h>
#include <net/netns/mib.h>
#include <net/tcp.h>
#include <uapi/linux/inet_diag.h>
#include <asm/ptrace.h>
#include "security.h"

struct gki_abi_probe_anchor {
	struct thread_info *f_thread_info;
	struct task_struct *f_task_struct;
	struct cred *f_cred;
	struct nsproxy *f_nsproxy;
	struct fs_struct *f_fs_struct;
	struct files_struct *f_files_struct;
	struct mm_struct *f_mm_struct;
	struct inode *f_inode;
	struct file *f_file;
	struct dentry *f_dentry;
	struct super_block *f_super_block;
	struct cgroup *f_cgroup;
	struct css_set *f_css_set;
	struct mem_cgroup *f_mem_cgroup;
	struct seccomp *f_seccomp;
	struct linux_binprm *f_linux_binprm;
	struct pt_regs *f_pt_regs;
	struct selinux_state *f_selinux_state;
	struct io_context *f_io_context;
	struct request *f_request;
	struct inet_connection_sock *f_inet_connection_sock;
	struct sk_psock *f_sk_psock;
	struct netns_mib *f_netns_mib;
	struct rate_sample *f_rate_sample;
	struct tcp_bbr_info *f_tcp_bbr_info;
	struct pipe_inode_info *f_pipe_inode_info;
};

volatile struct gki_abi_probe_anchor *gki_abi_probe_keep;
"""

ABI_PROBE_KBUILD = """obj-m := abi_probe.o
ccflags-y += -I$(srctree)/security/selinux/include -I$(src)/selinux_stub -g -gz=none
CFLAGS_REMOVE_abi_probe.o := $(CC_FLAGS_LTO)
"""


@dataclasses.dataclass(frozen=True)
class FieldInfo:
    name: str
    offset: int
    size: int
    bit_offset: Optional[int] = None
    bit_width: Optional[int] = None
    decl: str = ""

    @property
    def layout_key(self) -> Tuple[int, Optional[int], Optional[int], int]:
        return (self.offset, self.bit_offset, self.bit_width, self.size)

    def format_loc(self) -> str:
        if self.bit_offset is not None:
            bw = f":{self.bit_width}" if self.bit_width is not None else ""
            return f"offset={self.offset}:{self.bit_offset}{bw}, size={self.size}"
        return f"offset={self.offset}, size={self.size}"


@dataclasses.dataclass
class StructLayout:
    name: str
    size: int
    fields: List[FieldInfo]

    def field_map(self) -> Dict[str, FieldInfo]:
        result: Dict[str, FieldInfo] = {}
        for f in self.fields:
            if f.name not in result:
                result[f.name] = f
            else:
                # 按偏移量消歧罕见的同名字段
                result[f"{f.name}@{f.offset}"] = f
        return result


@dataclasses.dataclass
class StructDiff:
    name: str
    ok: bool
    ref_size: Optional[int]
    target_size: Optional[int]
    ref_field_count: int
    target_field_count: int
    errors: List[str] = dataclasses.field(default_factory=list)
    notes: List[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class ConfigDiff:
    option: str
    ref_val: str
    target_val: str
    ok: bool


def build_toolchain_env(
    root: Path = ROOT,
    base_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """构建与 scripts/env.sh 工具链发现逻辑一致的子进程环境变量。"""
    env = dict(os.environ if base_env is None else base_env)
    env["LC_ALL"] = "C.UTF-8"

    path_entries: List[str] = []
    clang_candidates = [
        root / "toolchain/clang-r584948c/bin",
        root / "toolchain/llvm-22.1.8/bin",
        Path("/usr/lib/llvm-22/bin"),
    ]
    for cdir in clang_candidates:
        if (cdir / "clang").is_file() and os.access(cdir / "clang", os.X_OK):
            path_entries.append(str(cdir))
            if not env.get("LIBCLANG_PATH"):
                lib_dir = cdir.parent / "lib"
                if lib_dir.is_dir():
                    env["LIBCLANG_PATH"] = str(lib_dir)
            break

    for tool_dir in (
        root / "toolchain/host-tools/bin",
        root / "toolchain/rust-1.91.1/bin",
    ):
        if tool_dir.is_dir():
            path_entries.append(str(tool_dir))

    existing_path = env.get("PATH", "")
    if path_entries:
        env["PATH"] = ":".join(path_entries) + (":" + existing_path if existing_path else "")

    env.setdefault("KBUILD_BUILD_HOST", "build-host")
    env.setdefault("KBUILD_BUILD_USER", "build-user")
    env.setdefault("KBUILD_BUILD_VERSION", "1")
    env.setdefault("KBUILD_BUILD_TIMESTAMP", "Sat Nov 21 00:00:00 UTC 2026")
    return env


def strip_attributes(text: str) -> str:
    """移除括号配平的 __attribute__((...)) 子句。"""
    out = text
    while True:
        idx = out.find("__attribute__")
        if idx == -1:
            break
        pstart = out.find("(", idx)
        if pstart == -1:
            break
        depth = 0
        pos = pstart
        while pos < len(out):
            if out[pos] == "(":
                depth += 1
            elif out[pos] == ")":
                depth -= 1
                if depth == 0:
                    pos += 1
                    break
            pos += 1
        out = out[:idx] + " " + out[pos:]
    return out


def _extract_field_name(decl: str) -> Tuple[Optional[str], Optional[int]]:
    """从 pahole 成员声明中提取 (field_name, bit_width)。"""
    cleaned = strip_attributes(decl).strip().rstrip(";").strip()
    if not cleaned:
        return None, None

    # 函数指针，例如 void (*free_inode)(struct inode *)
    fn_m = re.search(r"\(\s*\*+\s*([A-Za-z_]\w*)\s*(?:\[[^\]]*\])*\s*\)", cleaned)
    if fn_m:
        return fn_m.group(1), None

    # 命名位域：pahole 输出 `name:1`，`:` 前无空格
    # 匿名位域填充：`unsigned int :0` 或 `int :4`（`:` 前有空格）
    bf_named = re.search(r"([A-Za-z_]\w*):(\d+)\s*$", cleaned)
    if bf_named:
        return bf_named.group(1), int(bf_named.group(2))
    if re.search(r"\s:\s*\d+\s*$", cleaned):
        return None, None

    # 去除末尾数组下标：regs[31]、arr[2][4]、flex[]
    no_arr = re.sub(r"(?:\s*\[[^\]]*\])+\s*$", "", cleaned).strip()
    ident = re.search(r"([A-Za-z_]\w*)\s*$", no_arr)
    if not ident:
        return None, None
    return ident.group(1), None


def _extract_closing_member_name(line_before_comment: str) -> Optional[str]:
    """提取 `} member[N] __attribute__(...);` 中 `}` 后的可选成员名。"""
    after_brace = line_before_comment.split("}", 1)[1]
    cleaned = strip_attributes(after_brace).strip().rstrip(";").strip()
    if not cleaned:
        return None
    no_arr = re.sub(r"(?:\s*\[[^\]]*\])+\s*$", "", cleaned).strip()
    m = re.fullmatch(r"([A-Za-z_]\w*)", no_arr)
    return m.group(1) if m else None


_COMMENT_LOC_RE = re.compile(r"/\*\s*(\d+)(?::\s*(\d+))?\s+(\d+)\s*\*/\s*$")
_SIZE_RE = re.compile(r"/\*\s*size:\s*(\d+)\b")
_OPEN_CONTAINER_RE = re.compile(r"^(?:struct|union|enum)\b[^;]*\{\s*$")


def parse_pahole_output(text: str) -> Dict[str, StructLayout]:
    """解析 `pahole -M -C ...` 输出为 StructLayout 字典。"""
    layouts: Dict[str, StructLayout] = {}
    blocks = re.split(r"(?=^struct\s+[A-Za-z_]\w*\s*\{)", text, flags=re.M)

    for block in blocks:
        block = block.strip()
        if not block:
            continue
        hdr = re.match(r"^struct\s+([A-Za-z_]\w*)\s*\{", block)
        if not hdr:
            continue
        struct_name = hdr.group(1)
        size_m = _SIZE_RE.search(block)
        if not size_m:
            raise ValueError(f"Could not find /* size: N */ for struct {struct_name}")
        struct_size = int(size_m.group(1))

        # 用于嵌套 struct/union/enum 容器的字段列表栈。
        # stack[0] 保存顶层结构体收集到的字段。
        stack: List[Tuple[str, List[FieldInfo]]] = [("root", [])]

        lines = block.splitlines()[1:]
        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped:
                continue
            # 纯注释行（cacheline、空洞、填充、大小汇总）
            if stripped.startswith("/*"):
                continue

            # 外层结构体闭合 `};`（仅在根层级生效）
            if len(stack) == 1 and re.match(r"^\}\s*(?:__attribute__.*)?;\s*$", stripped):
                break

            # 嵌套容器起始：`struct {`、`union {`、`enum foo {` 等
            if _OPEN_CONTAINER_RE.match(stripped):
                kind = stripped.split(None, 1)[0]
                stack.append((kind, []))
                continue

            # 嵌套容器闭合：`} [name] [__attribute__(...)]; [/* off sz */]`
            if stripped.startswith("}") and len(stack) > 1:
                kind, children = stack.pop()
                loc_m = _COMMENT_LOC_RE.search(stripped)
                before_comment = stripped[: loc_m.start()] if loc_m else stripped
                member_name = _extract_closing_member_name(before_comment)

                if kind == "enum":
                    # 结构体内的枚举字段：若具名且带位置注释则记录为叶子字段
                    if member_name and loc_m:
                        stack[-1][1].append(
                            FieldInfo(
                                name=member_name,
                                offset=int(loc_m.group(1)),
                                bit_offset=int(loc_m.group(2)) if loc_m.group(2) is not None else None,
                                size=int(loc_m.group(3)),
                                decl=f"enum {member_name}",
                            )
                        )
                    continue

                if member_name:
                    if children:
                        for child in children:
                            stack[-1][1].append(
                                FieldInfo(
                                    name=f"{member_name}.{child.name}",
                                    offset=child.offset,
                                    size=child.size,
                                    bit_offset=child.bit_offset,
                                    bit_width=child.bit_width,
                                    decl=child.decl,
                                )
                            )
                    elif loc_m:
                        stack[-1][1].append(
                            FieldInfo(
                                name=member_name,
                                offset=int(loc_m.group(1)),
                                bit_offset=int(loc_m.group(2)) if loc_m.group(2) is not None else None,
                                size=int(loc_m.group(3)),
                                decl=f"{kind} {member_name}",
                            )
                        )
                else:
                    # 匿名 struct/union：将子字段展平到外层作用域
                    stack[-1][1].extend(children)
                continue

            # 内联 enum 内部（枚举项行不带 /* off sz */）
            if stack[-1][0] == "enum":
                continue

            # 带 /* offset[:bit] size */ 的常规叶子数据成员
            loc_m = _COMMENT_LOC_RE.search(stripped)
            if not loc_m:
                continue
            decl_part = stripped[: loc_m.start()].strip()
            fname, bwidth = _extract_field_name(decl_part)
            if not fname:
                continue

            stack[-1][1].append(
                FieldInfo(
                    name=fname,
                    offset=int(loc_m.group(1)),
                    bit_offset=int(loc_m.group(2)) if loc_m.group(2) is not None else None,
                    bit_width=bwidth,
                    size=int(loc_m.group(3)),
                    decl=decl_part,
                )
            )

        layouts[struct_name] = StructLayout(
            name=struct_name,
            size=struct_size,
            fields=stack[0][1],
        )

    return layouts


def run_pahole(
    elf_path: Path,
    structs: Sequence[str],
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, StructLayout]:
    """对 ELF 目标文件或 vmlinux 运行 pahole 并解析目标结构体。

    对 vmlinux 优先使用 BTF（毫秒级且不受 Rust DWARF variant_part 报错截断影响）；
    对普通 .o 目标文件优先使用 DWARF。若首个格式未覆盖全部目标结构体，自动用另一格式补齐。
    """
    class_arg = ",".join(structs)
    fmts = ("btf", "dwarf") if elf_path.suffix != ".o" else ("dwarf", "btf")
    merged: Dict[str, StructLayout] = {}
    last_err = ""
    for fmt in fmts:
        cmd = ["pahole", "-F", fmt, "-M", "-C", class_arg, str(elf_path)]
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        if proc.stdout.strip():
            parsed = parse_pahole_output(proc.stdout)
            for k, v in parsed.items():
                merged.setdefault(k, v)
            if all(s in merged for s in structs):
                return merged
        last_err = proc.stderr.strip() or f"exit code {proc.returncode}"
    if merged:
        return merged
    raise RuntimeError(f"pahole failed on {elf_path}: {last_err}")


def compare_struct_layout(
    ref: Optional[StructLayout],
    target: Optional[StructLayout],
    struct_name: str,
) -> StructDiff:
    """比对单个结构体在 ref（GKI）与 target 间的布局。"""
    if ref is None or target is None:
        errs = []
        if ref is None:
            errs.append(f"missing struct {struct_name} in reference")
        if target is None:
            errs.append(f"missing struct {struct_name} in target")
        return StructDiff(
            name=struct_name,
            ok=False,
            ref_size=ref.size if ref else None,
            target_size=target.size if target else None,
            ref_field_count=len(ref.fields) if ref else 0,
            target_field_count=len(target.fields) if target else 0,
            errors=errs,
        )

    ref_map = ref.field_map()
    tgt_map = target.field_map()
    errors: List[str] = []
    notes: List[str] = []

    if struct_name == "task_struct":
        return _compare_task_struct(ref, target, ref_map, tgt_map)
    if struct_name == "selinux_state":
        return _compare_selinux_state(ref, target, ref_map, tgt_map)

    if ref.size != target.size:
        errors.append(
            f"sizeof(struct {struct_name}) drift: ref={ref.size} target={target.size} "
            f"(delta={target.size - ref.size:+d} bytes)"
        )

    for fname, rf in ref_map.items():
        tf = tgt_map.get(fname)
        if tf is None:
            errors.append(f"missing field '{fname}' (ref {rf.format_loc()})")
        elif rf.layout_key != tf.layout_key:
            errors.append(
                f"field '{fname}' drift: ref({rf.format_loc()}) != target({tf.format_loc()})"
            )

    for fname, tf in tgt_map.items():
        if fname not in ref_map:
            errors.append(f"unexpected extra field '{fname}' (target {tf.format_loc()})")

    return StructDiff(
        name=struct_name,
        ok=not errors,
        ref_size=ref.size,
        target_size=target.size,
        ref_field_count=len(ref.fields),
        target_field_count=len(target.fields),
        errors=errors,
        notes=notes,
    )


def _compare_task_struct(
    ref: StructLayout,
    target: StructLayout,
    ref_map: Dict[str, FieldInfo],
    tgt_map: Dict[str, FieldInfo],
) -> StructDiff:
    """比对 task_struct：严格零字节漂移，并校验 KABI 槽位 1..3 的 SYSVIPC 映射。"""
    errors: List[str] = []
    notes: List[str] = []

    if ref.size != target.size:
        errors.append(
            f"sizeof(struct task_struct) drift: ref={ref.size} target={target.size} "
            f"(delta={target.size - ref.size:+d} bytes)"
        )

    allowed_extra: set[str] = set()
    allowed_replaced_kabi: set[str] = set()

    # 检查 KABI 槽位 1 -> sysvsem
    if "sysvsem" in tgt_map and "sysvsem" not in ref_map:
        tf = tgt_map["sysvsem"]
        rk1 = ref_map.get("__kabi_reserved1")
        if rk1 is None:
            errors.append(
                f"target has 'sysvsem' ({tf.format_loc()}) but ref has no '__kabi_reserved1'"
            )
        elif tf.offset == rk1.offset and tf.size <= rk1.size and tf.bit_offset is None:
            allowed_extra.add("sysvsem")
            allowed_replaced_kabi.add("__kabi_reserved1")
            notes.append(
                f"KABI slot 1 (__kabi_reserved1 @ {rk1.offset}, {rk1.size}B) -> "
                f"sysvsem @ {tf.offset} ({tf.size}B)"
            )
        else:
            errors.append(
                f"sysvsem NOT in KABI slot 1: target({tf.format_loc()}) vs "
                f"ref __kabi_reserved1({rk1.format_loc()})"
            )

    # 检查 KABI 槽位 2（单槽指针，推荐且保持 gendwarfksyms --stable CRC）或旧双槽 2..3 -> sysvshm
    if "sysvshm" in tgt_map and "sysvshm" not in ref_map:
        tf = tgt_map["sysvshm"]
        rk2 = ref_map.get("__kabi_reserved2")
        rk3 = ref_map.get("__kabi_reserved3")
        if rk2 is None:
            errors.append(
                f"target has 'sysvshm' ({tf.format_loc()}) but ref lacks __kabi_reserved2"
            )
        elif tf.offset == rk2.offset and tf.size <= rk2.size and tf.bit_offset is None:
            allowed_extra.add("sysvshm")
            allowed_replaced_kabi.add("__kabi_reserved2")
            notes.append(
                f"KABI slot 2 (__kabi_reserved2 @ {rk2.offset}, {rk2.size}B) -> "
                f"sysvshm @ {tf.offset} ({tf.size}B); __kabi_reserved3 preserved"
            )
        elif (
            rk3 is not None
            and rk3.offset == rk2.offset + rk2.size
            and tf.offset == rk2.offset
            and tf.size <= rk2.size + rk3.size
            and tf.bit_offset is None
        ):
            allowed_extra.add("sysvshm")
            allowed_replaced_kabi.update({"__kabi_reserved2", "__kabi_reserved3"})
            notes.append(
                f"KABI slots 2..3 (__kabi_reserved2..3 @ {rk2.offset}, {rk2.size + rk3.size}B) -> "
                f"sysvshm @ {tf.offset} ({tf.size}B)"
            )
        else:
            errors.append(
                f"sysvshm NOT in KABI slot 2 (or 2..3): target({tf.format_loc()}) vs "
                f"ref __kabi_reserved2({rk2.format_loc()})"
            )

    # 验证所有 ref 字段（含 __kabi_reserved4）偏移量与大小完全一致
    for fname, rf in ref_map.items():
        tf = tgt_map.get(fname)
        if tf is None:
            if fname in allowed_replaced_kabi:
                continue
            errors.append(f"missing field '{fname}' (ref {rf.format_loc()})")
        elif rf.layout_key != tf.layout_key:
            errors.append(
                f"field '{fname}' drift: ref({rf.format_loc()}) != target({tf.format_loc()})"
            )

    for fname, tf in tgt_map.items():
        if fname not in ref_map and fname not in allowed_extra:
            errors.append(f"unexpected extra field '{fname}' (target {tf.format_loc()})")

    return StructDiff(
        name="task_struct",
        ok=not errors,
        ref_size=ref.size,
        target_size=target.size,
        ref_field_count=len(ref.fields),
        target_field_count=len(target.fields),
        errors=errors,
        notes=notes,
    )


def _compare_selinux_state(
    ref: StructLayout,
    target: StructLayout,
    ref_map: Dict[str, FieldInfo],
    tgt_map: Dict[str, FieldInfo],
) -> StructDiff:
    """比对 selinux_state：所有 ref 字段偏移零差异，允许末尾追加 2 个 bool 字段。"""
    errors: List[str] = []
    notes: List[str] = []
    allowed_trailing = {"android_netlink_route", "android_netlink_getneigh"}

    last_ref_end = max((f.offset + f.size for f in ref.fields), default=0)

    for fname, rf in ref_map.items():
        tf = tgt_map.get(fname)
        if tf is None:
            errors.append(f"missing field '{fname}' (ref {rf.format_loc()})")
        elif rf.layout_key != tf.layout_key:
            errors.append(
                f"field '{fname}' drift: ref({rf.format_loc()}) != target({tf.format_loc()})"
            )

    extra_fields = [tf for fname, tf in tgt_map.items() if fname not in ref_map]
    if not extra_fields:
        if ref.size != target.size:
            errors.append(
                f"sizeof(struct selinux_state) drift: ref={ref.size} target={target.size}"
            )
    else:
        bad_extra = [tf for tf in extra_fields if tf.name not in allowed_trailing]
        for tf in bad_extra:
            errors.append(f"unexpected extra field '{tf.name}' (target {tf.format_loc()})")

        trailing_ok = [tf for tf in extra_fields if tf.name in allowed_trailing]
        for tf in trailing_ok:
            if tf.offset < last_ref_end or tf.size != 1:
                errors.append(
                    f"selinux_state field '{tf.name}' is not a valid trailing bool: "
                    f"{tf.format_loc()} (ref last field ends at {last_ref_end})"
                )

        if target.size < ref.size or target.size > ref.size + 8:
            errors.append(
                f"sizeof(struct selinux_state) unexpected growth: ref={ref.size} target={target.size}"
            )
        elif not errors and trailing_ok:
            names = ", ".join(f"{tf.name}@{tf.offset}" for tf in sorted(trailing_ok, key=lambda x: x.offset))
            notes.append(
                f"trailing extension ({names}); size {ref.size}->{target.size}, "
                f"0 offset diff across all {len(ref.fields)} GKI fields"
            )

    return StructDiff(
        name="selinux_state",
        ok=not errors,
        ref_size=ref.size,
        target_size=target.size,
        ref_field_count=len(ref.fields),
        target_field_count=len(target.fields),
        errors=errors,
        notes=notes,
    )


def parse_dot_config(path: Path) -> Dict[str, str]:
    """解析内核 .config 为 {CONFIG_FOO: value}（显式未设置项记为 'n'）。"""
    cfg: Dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m_set = re.match(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$", line)
        if m_set:
            cfg[m_set.group(1)] = m_set.group(2)
            continue
        m_unset = re.match(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$", line)
        if m_unset:
            cfg[m_unset.group(1)] = "n"
    return cfg


def compare_abi_configs(
    ref_cfg: Dict[str, str],
    target_cfg: Dict[str, str],
    options: Sequence[str] = REQUIRED_ABI_CONFIGS,
) -> List[ConfigDiff]:
    """比对 ref 与 target 之间必需的 KSU/GKI ABI 配置项。"""
    diffs: List[ConfigDiff] = []
    for opt in options:
        rv = ref_cfg.get(opt, "n")
        tv = target_cfg.get(opt, "n")
        diffs.append(ConfigDiff(option=opt, ref_val=rv, target_val=tv, ok=(rv == tv)))
    return diffs


def read_build_constants(common_dir: Path) -> Tuple[str, str]:
    """从 src/common/build.config.constants 读取 (BRANCH, KMI_GENERATION)。"""
    constants = common_dir / "build.config.constants"
    text = constants.read_text(encoding="utf-8")
    m_branch = re.search(r'^BRANCH="([^"]+)"', text, flags=re.M)
    m_gen = re.search(r'^KMI_GENERATION=(\d+)', text, flags=re.M)
    if not m_branch or not m_gen:
        raise ValueError(f"Could not parse BRANCH / KMI_GENERATION from {constants}")
    return m_branch.group(1), m_gen.group(1)


def parse_ksud_kmi(kernel_release: str) -> Optional[Tuple[str, str, Optional[str]]]:
    """使用官方 ksud KMI 正则解析 kernel.release。

    返回 (kmi_base, kmi_full, kmi_gen)，例如：
      '6.18.70-android17-6-4k' -> ('android17-6.18', 'android17-6.18-kg6', '6')
    若 release 不匹配 ksud 正则则返回 None。
    """
    m = KSUD_KMI_RE.search(kernel_release.strip())
    if not m:
        return None
    kver, android_ver, kmi_gen = m.group(1), m.group(2), m.group(3)
    kmi_base = f"{android_ver}-{kver}"
    kmi_full = f"{kmi_base}-kg{kmi_gen}" if kmi_gen is not None else kmi_base
    return kmi_base, kmi_full, kmi_gen


def check_kernel_release(
    kernel_release: str,
    expected_branch: str,
    expected_kmi_gen: str,
) -> Tuple[bool, str]:
    """校验 kernel.release 是否符合 ksud KMI 正则及 build.config.constants 定义。"""
    rel = kernel_release.strip()
    expected_full = f"{expected_branch}-kg{expected_kmi_gen}"
    parsed = parse_ksud_kmi(rel)
    if parsed is None:
        return (
            False,
            f"kernel.release '{rel}' does NOT match ksud KMI regex "
            f"(expected {expected_full})",
        )
    kmi_base, kmi_full, kmi_gen = parsed
    if kmi_base != expected_branch or kmi_gen != expected_kmi_gen:
        return (
            False,
            f"kernel.release '{rel}' parsed as '{kmi_full}', expected '{expected_full}'",
        )
    return True, f"{rel} -> {kmi_full} (matches {expected_branch}, KMI_GENERATION={expected_kmi_gen})"


def _write_probe_dir(probe_dir: Path) -> None:
    (probe_dir / "selinux_stub").mkdir(parents=True, exist_ok=True)
    (probe_dir / "selinux_stub/flask.h").write_text("", encoding="utf-8")
    (probe_dir / "abi_probe.c").write_text(ABI_PROBE_C, encoding="utf-8")
    (probe_dir / "Kbuild").write_text(ABI_PROBE_KBUILD, encoding="utf-8")


def _run_checked(
    cmd: Sequence[str],
    env: Dict[str, str],
    label: str,
    cwd: Optional[Path] = None,
) -> None:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0:
        tail = "\n".join(proc.stdout.splitlines()[-40:])
        raise RuntimeError(f"{label} failed (rc={proc.returncode}):\n{tail}")


def parse_abi_stg_symbols(stg_path: Path) -> Dict[str, int]:
    """从 Google 官方 abi.stg 解析所有带 CRC 的导出 KMI 符号 -> {name: crc_int}。"""
    text = stg_path.read_text(encoding="utf-8", errors="replace")
    syms: Dict[str, int] = {}
    for m in re.finditer(r"elf_symbol\s*\{([^}]*)\}", text):
        blk = m.group(1)
        nm = re.search(r'name:\s*"([^"]+)"', blk)
        crc = re.search(r"crc:\s*(0x[0-9a-fA-F]+)", blk)
        if nm and crc:
            syms[nm.group(1)] = int(crc.group(1), 16)
    return syms


def parse_abi_stg_struct_sizes(stg_path: Path, names: Sequence[str]) -> Dict[str, int]:
    """从 Google 官方 abi.stg 提取指定结构体/联合体的权威字节大小。"""
    text = stg_path.read_text(encoding="utf-8", errors="replace")
    wanted = set(names)
    sizes: Dict[str, int] = {}
    pat = re.compile(
        r'struct_union\s*\{\s*id:\s*0x[0-9a-fA-F]+\s*kind:\s*(?:STRUCT|UNION)\s*'
        r'name:\s*"([^"]+)"\s*definition\s*\{\s*bytesize:\s*(\d+)'
    )
    for m in pat.finditer(text):
        nm = m.group(1)
        if nm in wanted and nm not in sizes:
            sizes[nm] = int(m.group(2))
    return sizes


def parse_module_symvers(symvers_path: Path) -> Dict[str, int]:
    """解析内核构建产物 Module.symvers -> {symbol: crc_int}。"""
    ours: Dict[str, int] = {}
    for line in symvers_path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split("\t")
        if len(parts) >= 2:
            try:
                ours[parts[1]] = int(parts[0], 16)
            except ValueError:
                continue
    return ours


def _probe_module_layout_crc(
    out_dir: Path,
    make_base: Sequence[str],
    env: Dict[str, str],
    jobs: int,
    role: str,
) -> Optional[int]:
    """编译 kernel/module/version.o 与 gendwarfksyms，并以 --stable 提取 module_layout CRC。"""
    _run_checked(
        list(make_base)
        + [
            "KBUILD_GENDWARFKSYMS_STABLE=1",
            "KCPPFLAGS=-D__ANDROID_COMMON_KERNEL__",
            f"-j{jobs}",
            "scripts/gendwarfksyms/gendwarfksyms",
            "kernel/module/version.o",
        ],
        env=env,
        label=f"{role} version.o + gendwarfksyms",
    )
    tool = out_dir / "scripts/gendwarfksyms/gendwarfksyms"
    obj = out_dir / "kernel/module/version.o"
    proc = subprocess.run(
        [str(tool), "--stable", str(obj)],
        input="module_layout\n",
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{role} gendwarfksyms failed: {proc.stderr.strip()}")
    m = re.search(r"#SYMVER\s+module_layout\s+(0x[0-9a-fA-F]+)", proc.stdout)
    return int(m.group(1), 16) if m else None


def _build_probe(
    role: str,
    common_dir: Path,
    out_dir: Path,
    probe_dir: Path,
    env: Dict[str, str],
    jobs: int,
    config_script: Optional[Path] = None,
    check_module_layout: bool = False,
) -> Tuple[Path, Path, str, Optional[int]]:
    """为 ref 或 target 完成配置、执行 prepare0 并编译 abi_probe.o（可选提取 module_layout CRC）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_probe_dir(probe_dir)

    make_base = [
        "make",
        "-C",
        str(common_dir),
        f"O={out_dir}",
        "ARCH=arm64",
        "LLVM=1",
        "LLVM_IAS=1",
        "LOCALVERSION=",
        "KBUILD_GENDWARFKSYMS_STABLE=1",
    ]

    if role == "ref":
        _run_checked(make_base + ["gki_defconfig"], env=env, label="ref gki_defconfig")
    elif role == "target":
        assert config_script is not None
        tgt_env = dict(env)
        _run_checked(
            ["bash", str(config_script), str(common_dir), str(out_dir)],
            env=tgt_env,
            label="target config_gki.sh",
        )
    else:
        raise ValueError(f"Unknown role: {role}")

    _run_checked(
        make_base + [f"-j{jobs}", "prepare0"],
        env=env,
        label=f"{role} prepare0",
    )

    _run_checked(
        make_base
        + [
            f"M={probe_dir}",
            "KCPPFLAGS=-D__ANDROID_COMMON_KERNEL__",
            f"-j{jobs}",
            "abi_probe.o",
        ],
        env=env,
        label=f"{role} abi_probe.o",
    )

    probe_obj = probe_dir / "abi_probe.o"
    if not probe_obj.is_file():
        raise RuntimeError(f"{role}: expected {probe_obj} was not produced")

    ml_crc: Optional[int] = None
    if check_module_layout:
        ml_crc = _probe_module_layout_crc(out_dir, make_base, env, jobs, role)

    krel_path = out_dir / "include/config/kernel.release"
    krel = krel_path.read_text(encoding="utf-8").strip() if krel_path.is_file() else ""
    return probe_obj, out_dir / ".config", krel, ml_crc


def run_compare_configs(
    common_dir: Path,
    config_script: Path,
    structs: Sequence[str],
    jobs: int,
    keep_temp: bool = False,
    extra_env: Optional[Dict[str, str]] = None,
    strict: bool = False,
    abi_stg: Optional[Path] = None,
) -> Dict[str, object]:
    """运行快速的头文件探针 ABI 一致性校验（gki_defconfig vs config_gki.sh）。"""
    t0 = time.monotonic()
    env = build_toolchain_env(ROOT)
    if extra_env:
        env.update(extra_env)
    if strict and "OP13_STRICT_GKI" not in (extra_env or {}):
        env["OP13_STRICT_GKI"] = "1"

    tmp_ctx = tempfile.TemporaryDirectory(prefix="op13_gki_abi_")
    td = Path(tmp_ctx.name)
    try:
        per_jobs = max(1, jobs // 2)
        ref_out = td / "ref_root/out"
        tgt_out = td / "tgt_root/out"
        ref_probe = td / "probe_ref"
        tgt_probe = td / "probe_target"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_ref = pool.submit(
                _build_probe,
                "ref",
                common_dir,
                ref_out,
                ref_probe,
                env,
                per_jobs,
                None,
                strict,
            )
            f_tgt = pool.submit(
                _build_probe,
                "target",
                common_dir,
                tgt_out,
                tgt_probe,
                env,
                per_jobs,
                config_script,
                strict,
            )
            ref_obj, ref_cfg_path, ref_krel, ref_ml_crc = f_ref.result()
            tgt_obj, tgt_cfg_path, tgt_krel, tgt_ml_crc = f_tgt.result()

        ref_layouts = run_pahole(ref_obj, structs, env=env)
        tgt_layouts = run_pahole(tgt_obj, structs, env=env)

        struct_diffs = [
            compare_struct_layout(ref_layouts.get(s), tgt_layouts.get(s), s)
            for s in structs
        ]

        # strict 模式下同时对照 Google 官方 abi.stg 结构体字节大小，防止同源码树自对比盲区
        stg_struct_diffs: List[Dict[str, object]] = []
        stg_path = abi_stg or (common_dir / "gki/aarch64/abi.stg")
        if strict and stg_path.is_file():
            stg_sizes = parse_abi_stg_struct_sizes(stg_path, structs)
            for s in structs:
                if s not in stg_sizes:
                    continue
                tl = tgt_layouts.get(s)
                tgt_sz = tl.size if tl is not None else -1
                stg_sz = stg_sizes[s]
                stg_struct_diffs.append(
                    {
                        "name": s,
                        "stg_size": stg_sz,
                        "target_size": tgt_sz,
                        "ok": tgt_sz == stg_sz,
                    }
                )

        ref_cfg = parse_dot_config(ref_cfg_path)
        tgt_cfg = parse_dot_config(tgt_cfg_path)
        cfg_opts = REQUIRED_ABI_CONFIGS + (STRICT_ABI_CONFIGS if strict else ())
        config_diffs = compare_abi_configs(ref_cfg, tgt_cfg, options=cfg_opts)

        branch, kmi_gen = read_build_constants(common_dir)
        krel_ok, krel_msg = check_kernel_release(tgt_krel, branch, kmi_gen)

        ml_check: Optional[Dict[str, object]] = None
        ml_ok = True
        if strict:
            ml_ok = (
                ref_ml_crc is not None
                and tgt_ml_crc is not None
                and tgt_ml_crc == ref_ml_crc
                and tgt_ml_crc == EXPECTED_GOOGLE_MODULE_LAYOUT_CRC
            )
            ml_check = {
                "ok": ml_ok,
                "expected": f"0x{EXPECTED_GOOGLE_MODULE_LAYOUT_CRC:08x}",
                "ref": f"0x{ref_ml_crc:08x}" if ref_ml_crc is not None else "missing",
                "target": f"0x{tgt_ml_crc:08x}" if tgt_ml_crc is not None else "missing",
            }

        elapsed = time.monotonic() - t0
        all_ok = (
            all(d.ok for d in struct_diffs)
            and all(c.ok for c in config_diffs)
            and all(d["ok"] for d in stg_struct_diffs)
            and krel_ok
            and ml_ok
        )

        return {
            "mode": "compare-configs-strict" if strict else "compare-configs",
            "ok": all_ok,
            "elapsed_sec": round(elapsed, 2),
            "ref_kernel_release": ref_krel,
            "target_kernel_release": tgt_krel,
            "kmi_check": {"ok": krel_ok, "message": krel_msg},
            "module_layout_check": ml_check,
            "stg_struct_sizes": stg_struct_diffs,
            "structs": struct_diffs,
            "configs": config_diffs,
            "temp_dir": str(td) if keep_temp else None,
        }
    finally:
        if not keep_temp:
            tmp_ctx.cleanup()
        else:
            # 分离 finalizer 以保留临时目录
            tmp_ctx._finalizer.detach()  # type: ignore[attr-defined]


def parse_ko_exports(ko_path: Path) -> Dict[str, int]:
    """从 ELF64 小端 .ko 文件的 .symtab/.strtab 提取全部 __crc_* 导出符号及 CRC32。"""
    data = ko_path.read_bytes()
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return {}
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    if shoff == 0 or shnum == 0 or shstrndx >= shnum:
        return {}
    secs = [
        struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize)
        for i in range(shnum)
    ]
    shstr_off = secs[shstrndx][4]
    by_name: Dict[str, Tuple[int, ...]] = {}
    for sec in secs:
        end = data.index(b"\0", shstr_off + sec[0])
        name = data[shstr_off + sec[0]:end].decode("utf-8", errors="replace")
        by_name[name] = sec
    symtab = by_name.get(".symtab")
    strtab = by_name.get(".strtab")
    if not symtab or not strtab:
        return {}

    out: Dict[str, int] = {}
    st_off, st_size = symtab[4], symtab[5]
    str_off = strtab[4]
    for off in range(st_off, st_off + st_size, 24):
        n_off, _info, _other, shndx, val, _sz = struct.unpack_from("<IBBHQQ", data, off)
        end = data.index(b"\0", str_off + n_off)
        nm = data[str_off + n_off:end].decode("utf-8", errors="replace")
        if nm.startswith("__crc_"):
            sym = nm[6:]
            if shndx == 0xFFF1:  # SHN_ABS
                out[sym] = val & 0xFFFFFFFF
            elif 0 < shndx < len(secs):
                sec = secs[shndx]
                # SHT_NOBITS(8) 不占文件偏移
                if sec[1] != 8 and sec[4] + val + 4 <= len(data):
                    out[sym] = struct.unpack_from("<I", data, sec[4] + val)[0]
    return out


def parse_ko_dir_exports(modules_dir: Path) -> Tuple[Dict[str, int], int, List[Dict[str, str]]]:
    """扫描目录中全部 .ko 文件的 __crc_* 导出符号，并记录跨模块同符号 CRC 冲突。"""
    merged: Dict[str, int] = {}
    providers: Dict[str, str] = {}
    conflicts: List[Dict[str, str]] = []
    ko_count = 0
    for ko_path in sorted(modules_dir.rglob("*.ko")):
        if not ko_path.is_file():
            continue
        ko_count += 1
        exps = parse_ko_exports(ko_path)
        for name, crc in exps.items():
            if name in merged and merged[name] != crc:
                conflicts.append(
                    {
                        "name": name,
                        "provider_a": providers[name],
                        "crc_a": f"0x{merged[name]:08x}",
                        "provider_b": ko_path.name,
                        "crc_b": f"0x{crc:08x}",
                    }
                )
            else:
                merged[name] = crc
                providers[name] = ko_path.name
    return merged, ko_count, conflicts


def run_check_stg(
    abi_stg: Path,
    symvers_path: Optional[Path] = None,
    vmlinux_target: Optional[Path] = None,
    structs: Sequence[str] = ALL_STRICT_STRUCTS,
    strict: bool = False,
    vmlinux_symvers: Optional[Path] = None,
    modules_dir: Optional[Path] = None,
) -> Dict[str, object]:
    """直接比对 Google 官方 abi.stg（全部 KMI 符号 CRC + 结构体大小）与当前构建或最终入包产物。"""
    t0 = time.monotonic()
    if not abi_stg.is_file():
        raise FileNotFoundError(f"abi.stg does not exist: {abi_stg}")

    stg_syms = parse_abi_stg_symbols(abi_stg)
    packed_mode = (vmlinux_symvers is not None) or (modules_dir is not None)
    provider_conflicts: List[Dict[str, str]] = []
    ko_count = 0

    if packed_mode:
        if vmlinux_symvers is None or not vmlinux_symvers.is_file():
            raise FileNotFoundError(f"vmlinux.symvers does not exist: {vmlinux_symvers}")
        if modules_dir is None or not modules_dir.is_dir():
            raise FileNotFoundError(f"modules dir does not exist: {modules_dir}")
        ours = parse_module_symvers(vmlinux_symvers)
        mod_exports, ko_count, mod_conflicts = parse_ko_dir_exports(modules_dir)
        provider_conflicts.extend(mod_conflicts)
        for name, crc in mod_exports.items():
            if name in ours and ours[name] != crc:
                provider_conflicts.append(
                    {
                        "name": name,
                        "provider_a": "vmlinux",
                        "crc_a": f"0x{ours[name]:08x}",
                        "provider_b": str(modules_dir),
                        "crc_b": f"0x{crc:08x}",
                    }
                )
            else:
                ours[name] = crc
    else:
        if symvers_path is None or not symvers_path.is_file():
            raise FileNotFoundError(f"Module.symvers does not exist: {symvers_path}")
        ours = parse_module_symvers(symvers_path)

    allowlist = frozenset() if strict else SOC_DELEGATED_MISSING_ALLOWLIST

    matched = 0
    mismatched: List[Dict[str, str]] = []
    missing_allowed: List[str] = []
    missing_unexpected: List[str] = []

    for name, ref_crc in sorted(stg_syms.items()):
        if name not in ours:
            if name in allowlist:
                missing_allowed.append(name)
            else:
                missing_unexpected.append(name)
        elif ours[name] == ref_crc:
            matched += 1
        else:
            mismatched.append(
                {
                    "name": name,
                    "stg_crc": f"0x{ref_crc:08x}",
                    "target_crc": f"0x{ours[name]:08x}",
                }
            )

    ml_crc = ours.get("module_layout")
    ml_ok = ml_crc == EXPECTED_GOOGLE_MODULE_LAYOUT_CRC
    ml_check = {
        "ok": ml_ok,
        "expected": f"0x{EXPECTED_GOOGLE_MODULE_LAYOUT_CRC:08x}",
        "target": f"0x{ml_crc:08x}" if ml_crc is not None else "missing",
    }

    stg_struct_diffs: List[Dict[str, object]] = []
    if vmlinux_target is not None and vmlinux_target.is_file():
        env = build_toolchain_env(ROOT)
        stg_sizes = parse_abi_stg_struct_sizes(abi_stg, structs)
        tgt_layouts = run_pahole(vmlinux_target, list(stg_sizes.keys()), env=env)
        for s in structs:
            if s not in stg_sizes:
                continue
            tl = tgt_layouts.get(s)
            tgt_sz = tl.size if tl is not None else -1
            stg_sz = stg_sizes[s]
            stg_struct_diffs.append(
                {
                    "name": s,
                    "stg_size": stg_sz,
                    "target_size": tgt_sz,
                    "ok": tgt_sz == stg_sz,
                }
            )

    elapsed = time.monotonic() - t0
    sym_ok = (len(mismatched) == 0) and (len(missing_unexpected) == 0) and (len(provider_conflicts) == 0)
    struct_ok = all(d["ok"] for d in stg_struct_diffs)
    all_ok = (ml_ok and sym_ok and struct_ok) if strict else True

    mode_name = (
        ("check-stg-packed-strict" if strict else "check-stg-packed")
        if packed_mode
        else ("check-stg-strict" if strict else "check-stg")
    )

    return {
        "mode": mode_name,
        "ok": all_ok,
        "elapsed_sec": round(elapsed, 2),
        "abi_stg": str(abi_stg),
        "symvers": str(vmlinux_symvers if packed_mode else symvers_path),
        "modules_dir": str(modules_dir) if packed_mode else None,
        "modules_scanned": ko_count if packed_mode else None,
        "vmlinux_target": str(vmlinux_target) if vmlinux_target else None,
        "module_layout_check": ml_check,
        "stg_symbols": {
            "total": len(stg_syms),
            "matched": matched,
            "mismatched_count": len(mismatched),
            "mismatched_sample": mismatched[:30],
            "missing_allowed_count": len(missing_allowed),
            "missing_unexpected_count": len(missing_unexpected),
            "missing_unexpected": missing_unexpected[:30],
            "provider_conflict_count": len(provider_conflicts),
            "provider_conflicts": provider_conflicts[:30],
        },
        "stg_struct_sizes": stg_struct_diffs,
        "structs": [],
        "configs": [],
        "kmi_check": None,
        "temp_dir": None,
    }


def run_compare_vmlinux(
    vmlinux_ref: Path,
    vmlinux_target: Path,
    structs: Sequence[str],
    config_ref: Optional[Path] = None,
    config_target: Optional[Path] = None,
) -> Dict[str, object]:
    """通过 pahole 直接比对两个 vmlinux 二进制的结构体布局。"""
    t0 = time.monotonic()
    env = build_toolchain_env(ROOT)

    for label, p in (("vmlinux-ref", vmlinux_ref), ("vmlinux-target", vmlinux_target)):
        if not p.is_file():
            raise FileNotFoundError(f"{label} does not exist: {p}")

    ref_layouts = run_pahole(vmlinux_ref, structs, env=env)
    tgt_layouts = run_pahole(vmlinux_target, structs, env=env)
    struct_diffs = [
        compare_struct_layout(ref_layouts.get(s), tgt_layouts.get(s), s)
        for s in structs
    ]

    config_diffs: List[ConfigDiff] = []
    if config_ref and config_target:
        config_diffs = compare_abi_configs(
            parse_dot_config(config_ref),
            parse_dot_config(config_target),
        )

    elapsed = time.monotonic() - t0
    all_ok = all(d.ok for d in struct_diffs) and all(c.ok for c in config_diffs)
    return {
        "mode": "vmlinux",
        "ok": all_ok,
        "elapsed_sec": round(elapsed, 2),
        "vmlinux_ref": str(vmlinux_ref),
        "vmlinux_target": str(vmlinux_target),
        "kmi_check": None,
        "structs": struct_diffs,
        "configs": config_diffs,
        "temp_dir": None,
    }


def format_report(result: Dict[str, object], verbose: bool = False) -> str:
    """格式化人类可读的校验报告。"""
    lines: List[str] = []
    mode = result["mode"]
    elapsed = result["elapsed_sec"]
    lines.append(f"=== GKI 6.18 ABI Parity Check ({mode}, {elapsed:.2f}s) ===")

    structs: List[StructDiff] = result["structs"]  # type: ignore[assignment]
    if structs:
        ok_structs = sum(1 for s in structs if s.ok)
        lines.append(f"\n[1] Struct Layout Parity: {ok_structs}/{len(structs)} PASS")
        for sd in structs:
            status = "PASS" if sd.ok else "FAIL"
            size_info = (
                f"size={sd.ref_size}B"
                if sd.ref_size == sd.target_size
                else f"ref={sd.ref_size}B target={sd.target_size}B"
            )
            if verbose or not sd.ok or sd.notes:
                lines.append(
                    f"  [{status}] struct {sd.name:<22} {size_info:<24} "
                    f"(fields: ref={sd.ref_field_count}, target={sd.target_field_count})"
                )
                for note in sd.notes:
                    lines.append(f"         note: {note}")
                for err in sd.errors[:15]:
                    lines.append(f"         DIFF: {err}")
                if len(sd.errors) > 15:
                    lines.append(f"         ... ({len(sd.errors) - 15} more diffs omitted)")
            else:
                lines.append(f"  [{status}] struct {sd.name:<22} {size_info}")

    configs: List[ConfigDiff] = result["configs"]  # type: ignore[assignment]
    if configs:
        ok_cfgs = sum(1 for c in configs if c.ok)
        lines.append(f"\n[2] KSU/GKI ABI Config Parity: {ok_cfgs}/{len(configs)} PASS")
        for cd in configs:
            if verbose or not cd.ok:
                status = "PASS" if cd.ok else "FAIL"
                lines.append(
                    f"  [{status}] {cd.option:<36} ref={cd.ref_val} target={cd.target_val}"
                )

    kmi = result.get("kmi_check")
    if isinstance(kmi, dict):
        status = "PASS" if kmi["ok"] else "FAIL"
        lines.append(f"\n[3] ksud KMI Release Check: {status}")
        lines.append(f"  [{status}] {kmi['message']}")

    ml = result.get("module_layout_check")
    if isinstance(ml, dict):
        status = "PASS" if ml["ok"] else "FAIL"
        lines.append(f"\n[4] module_layout CRC Check (gendwarfksyms --stable): {status}")
        ref_part = f" ref={ml['ref']}" if "ref" in ml else ""
        lines.append(
            f"  [{status}] expected={ml['expected']}{ref_part} target={ml['target']}"
        )

    stg_syms = result.get("stg_symbols")
    if isinstance(stg_syms, dict):
        mod_note = (
            f" ({result['modules_scanned']} packed .ko)"
            if result.get("modules_scanned") is not None
            else ""
        )
        lines.append(
            f"\n[5] Official abi.stg KMI Symbols{mod_note}: matched={stg_syms['matched']}/{stg_syms['total']}, "
            f"mismatched={stg_syms['mismatched_count']}, "
            f"missing_soc_allowlist={stg_syms['missing_allowed_count']}, "
            f"missing_unexpected={stg_syms['missing_unexpected_count']}, "
            f"provider_conflicts={stg_syms.get('provider_conflict_count', 0)}"
        )
        for item in stg_syms.get("mismatched_sample", [])[:15]:
            lines.append(
                f"  [DIFF] {item['name']:<40} stg={item['stg_crc']} target={item['target_crc']}"
            )
        for name in stg_syms.get("missing_unexpected", [])[:15]:
            lines.append(f"  [MISS] {name}")
        for item in stg_syms.get("provider_conflicts", [])[:15]:
            lines.append(
                f"  [CONF] {item['name']:<40} {item['provider_a']}={item['crc_a']} vs {item['provider_b']}={item['crc_b']}"
            )

    stg_sizes = result.get("stg_struct_sizes")
    if isinstance(stg_sizes, list) and stg_sizes:
        ok_sz = sum(1 for d in stg_sizes if d["ok"])
        lines.append(f"\n[6] Official abi.stg Struct Byte Sizes: {ok_sz}/{len(stg_sizes)} PASS")
        for d in stg_sizes:
            if verbose or not d["ok"]:
                status = "PASS" if d["ok"] else "FAIL"
                lines.append(
                    f"  [{status}] {d['name']:<24} stg={d['stg_size']}B target={d['target_size']}B"
                )

    if result.get("temp_dir"):
        lines.append(f"\n(kept temp dir: {result['temp_dir']})")

    overall = "PASS" if result["ok"] else "FAIL"
    lines.append(f"\nOVERALL: {overall}")
    return "\n".join(lines)


def serialize_result_json(result: Dict[str, object]) -> str:
    """将校验结果序列化为 JSON。"""
    payload = dict(result)
    payload["structs"] = [dataclasses.asdict(s) for s in result["structs"]]  # type: ignore[arg-type]
    payload["configs"] = [dataclasses.asdict(c) for c in result["configs"]]  # type: ignore[arg-type]
    return json.dumps(payload, indent=2)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="校验 GKI 6.18 零字节结构体布局漂移与 KMI/配置一致性。"
    )
    parser.add_argument(
        "--compare-configs",
        action="store_true",
        help="通过轻量 abi_probe.o 对比纯净 gki_defconfig 与 tools/config_gki.sh（默认）。",
    )
    parser.add_argument(
        "--check-stg",
        action="store_true",
        help="直接比对 Google 官方 abi.stg 与 Module.symvers / vmlinux 的全量 KMI CRC 与结构体大小。",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="严格对齐模式（对应 OP13_STRICT_GKI=1）：校验全部 26 结构体、32 项配置、module_layout=0xee9c6aa0 及全量 abi.stg CRC。",
    )
    parser.add_argument(
        "--abi-stg",
        type=Path,
        default=DEFAULT_ABI_STG,
        help=f"Google 官方 abi.stg 路径（默认：{DEFAULT_ABI_STG}）。",
    )
    parser.add_argument(
        "--symvers",
        type=Path,
        default=DEFAULT_SYMVERS,
        help=f"--check-stg 编译层校验的 Module.symvers 路径（默认：{DEFAULT_SYMVERS}）。",
    )
    parser.add_argument(
        "--vmlinux-symvers",
        type=Path,
        default=None,
        help="--check-stg 打包层校验的 vmlinux.symvers 路径（需配合 --modules-dir）。",
    )
    parser.add_argument(
        "--modules-dir",
        type=Path,
        default=None,
        help="--check-stg 打包层校验的实际入包 .ko 目录路径（需配合 --vmlinux-symvers）。",
    )
    parser.add_argument(
        "--vmlinux-ref",
        type=Path,
        help="参考 GKI vmlinux 二进制路径（启用 vmlinux 对比模式）。",
    )
    parser.add_argument(
        "--vmlinux-target",
        type=Path,
        help="目标 vmlinux 二进制路径（用于 vmlinux 对比模式或 --check-stg 结构体大小核验）。",
    )
    parser.add_argument(
        "--config-ref",
        type=Path,
        help="--vmlinux-ref 模式下可选的参考 .config 路径。",
    )
    parser.add_argument(
        "--config-target",
        type=Path,
        help="--vmlinux-target 模式下可选的目标 .config 路径。",
    )
    parser.add_argument(
        "--common",
        type=Path,
        default=DEFAULT_COMMON,
        help=f"ACK 6.18 内核源码路径（默认：{DEFAULT_COMMON}）。",
    )
    parser.add_argument(
        "--config-script",
        type=Path,
        default=DEFAULT_CONFIG_SCRIPT,
        help=f"config_gki.sh 脚本路径（默认：{DEFAULT_CONFIG_SCRIPT}）。",
    )
    parser.add_argument(
        "--structs",
        type=str,
        default=None,
        help="以逗号分隔的待比对结构体列表（默认：标准 18 项，--strict/--check-stg 为全部 26 项）。",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=os.cpu_count() or 4,
        help="--compare-configs 模式下的并行构建任务总数。",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出机器可读的 JSON 格式结果。",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="即使全部 PASS 也显示逐项配置与结构体详情。",
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="在 --compare-configs 模式下保留临时构建目录。",
    )

    args = parser.parse_args(argv)
    strict = args.strict or (os.environ.get("OP13_STRICT_GKI", "1") == "1")

    if bool(args.vmlinux_symvers) ^ bool(args.modules_dir):
        parser.error("--vmlinux-symvers and --modules-dir must be provided together")
    if (args.vmlinux_symvers or args.modules_dir) and not args.check_stg:
        parser.error("--vmlinux-symvers/--modules-dir require --check-stg")

    if not args.check_stg:
        if bool(args.vmlinux_ref) ^ bool(args.vmlinux_target):
            parser.error("--vmlinux-ref and --vmlinux-target must be provided together")
        if args.compare_configs and args.vmlinux_ref:
            parser.error("--compare-configs cannot be combined with --vmlinux-ref/--vmlinux-target")

    default_structs = ALL_STRICT_STRUCTS if (strict or args.check_stg) else CRITICAL_STRUCTS
    structs = (
        [s.strip() for s in args.structs.split(",") if s.strip()]
        if args.structs
        else list(default_structs)
    )
    if not structs:
        parser.error("--structs must specify at least one struct")

    need_pahole = (not args.check_stg) or bool(args.vmlinux_target and args.vmlinux_target.is_file())
    if need_pahole and not shutil.which("pahole", path=build_toolchain_env(ROOT).get("PATH")):
        print("check_gki_abi: pahole not found on PATH", file=sys.stderr)
        return 2

    try:
        if args.check_stg:
            result = run_check_stg(
                abi_stg=args.abi_stg,
                symvers_path=args.symvers,
                vmlinux_target=args.vmlinux_target,
                structs=structs,
                strict=strict,
                vmlinux_symvers=args.vmlinux_symvers,
                modules_dir=args.modules_dir,
            )
        elif args.vmlinux_ref and args.vmlinux_target:
            result = run_compare_vmlinux(
                vmlinux_ref=args.vmlinux_ref,
                vmlinux_target=args.vmlinux_target,
                structs=structs,
                config_ref=args.config_ref,
                config_target=args.config_target,
            )
        else:
            result = run_compare_configs(
                common_dir=args.common,
                config_script=args.config_script,
                structs=structs,
                jobs=max(1, args.jobs),
                keep_temp=args.keep_temp,
                strict=strict,
                abi_stg=args.abi_stg,
            )
    except Exception as exc:
        print(f"check_gki_abi: ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(serialize_result_json(result))
    else:
        print(format_report(result, verbose=args.verbose))

    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
