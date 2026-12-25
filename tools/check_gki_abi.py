#!/usr/bin/env python3
"""Host-side GKI 6.18 ABI parity verifier.

Mathematically verifies zero-byte struct layout drift and KMI/hardening config
parity between Google's official android17-6.18 gki_defconfig and our
OP13_GKI_ABI=1 configuration (or directly between two compiled vmlinux images
via pahole).

Modes:
  1. --compare-configs (default):
     Configures pure gki_defconfig (ref) and OP13_GKI_ABI=1 (target) in temp
     build directories, compiles a tiny DWARF probe object (abi_probe.o) for
     each, and compares all 18 critical kernel structs via pahole, plus the
     20 required KSU/GKI ABI config options and ksud KMI release string.

  2. --vmlinux-ref <path> --vmlinux-target <path>:
     Directly compares the 18 critical kernel structs via pahole between two
     vmlinux binaries (with optional --config-ref / --config-target checks).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_COMMON = ROOT / "src/common"
DEFAULT_CONFIG_SCRIPT = ROOT / "tools/config_gki.sh"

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

# Official ksud KMI regex (KernelSU userspace/ksud)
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
                # Disambiguate rare duplicate names by offset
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
    """Build subprocess environment matching scripts/env.sh toolchain discovery."""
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
    """Remove __attribute__((...)) clauses with balanced parentheses."""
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
    """Extract (field_name, bit_width) from a pahole member declaration."""
    cleaned = strip_attributes(decl).strip().rstrip(";").strip()
    if not cleaned:
        return None, None

    # Function pointer: e.g. void (*free_inode)(struct inode *)
    fn_m = re.search(r"\(\s*\*+\s*([A-Za-z_]\w*)\s*(?:\[[^\]]*\])*\s*\)", cleaned)
    if fn_m:
        return fn_m.group(1), None

    # Named bitfield: pahole prints `name:1` with no space before `:`
    # Unnamed bitfield padding: `unsigned int :0` or `int :4` (space before `:`)
    bf_named = re.search(r"([A-Za-z_]\w*):(\d+)\s*$", cleaned)
    if bf_named:
        return bf_named.group(1), int(bf_named.group(2))
    if re.search(r"\s:\s*\d+\s*$", cleaned):
        return None, None

    # Strip trailing array subscripts: regs[31], arr[2][4], flex[]
    no_arr = re.sub(r"(?:\s*\[[^\]]*\])+\s*$", "", cleaned).strip()
    ident = re.search(r"([A-Za-z_]\w*)\s*$", no_arr)
    if not ident:
        return None, None
    return ident.group(1), None


def _extract_closing_member_name(line_before_comment: str) -> Optional[str]:
    """Extract optional member name after `}` in `} member[N] __attribute__(...);`."""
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
    """Parse `pahole -M -C ...` output into a dict of StructLayout objects."""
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

        # Stack of field lists for nested struct/union/enum containers.
        # stack[0] is the top-level struct's collected fields.
        stack: List[Tuple[str, List[FieldInfo]]] = [("root", [])]

        lines = block.splitlines()[1:]
        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped:
                continue
            # Pure comment lines (cachelines, holes, padding, size summary)
            if stripped.startswith("/*"):
                continue

            # Outer struct closing `};` (only when at root depth)
            if len(stack) == 1 and re.match(r"^\}\s*(?:__attribute__.*)?;\s*$", stripped):
                break

            # Nested container opening: `struct {`, `union {`, `enum foo {`, etc.
            if _OPEN_CONTAINER_RE.match(stripped):
                kind = stripped.split(None, 1)[0]
                stack.append((kind, []))
                continue

            # Nested container closing: `} [name] [__attribute__(...)]; [/* off sz */]`
            if stripped.startswith("}") and len(stack) > 1:
                kind, children = stack.pop()
                loc_m = _COMMENT_LOC_RE.search(stripped)
                before_comment = stripped[: loc_m.start()] if loc_m else stripped
                member_name = _extract_closing_member_name(before_comment)

                if kind == "enum":
                    # Enum field inside struct: record as leaf if named and has loc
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
                    # Anonymous struct/union: flatten children into enclosing scope
                    stack[-1][1].extend(children)
                continue

            # Inside an inline enum body (enumerator lines have no /* off sz */)
            if stack[-1][0] == "enum":
                continue

            # Regular leaf data member with /* offset[:bit] size */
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
    """Run pahole on an ELF object or vmlinux and parse the requested structs."""
    class_arg = ",".join(structs)
    last_err = ""
    for fmt in ("dwarf", "btf"):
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
            if parsed:
                return parsed
        last_err = proc.stderr.strip() or f"exit code {proc.returncode}"
    raise RuntimeError(f"pahole failed on {elf_path}: {last_err}")


def compare_struct_layout(
    ref: Optional[StructLayout],
    target: Optional[StructLayout],
    struct_name: str,
) -> StructDiff:
    """Compare a single struct layout between ref (GKI) and target."""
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
    """Compare task_struct with strict 0-byte drift and KABI slot 1..3 SYSVIPC mapping."""
    errors: List[str] = []
    notes: List[str] = []

    if ref.size != target.size:
        errors.append(
            f"sizeof(struct task_struct) drift: ref={ref.size} target={target.size} "
            f"(delta={target.size - ref.size:+d} bytes)"
        )

    allowed_extra: set[str] = set()
    allowed_replaced_kabi: set[str] = set()

    # Check KABI slot 1 -> sysvsem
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

    # Check KABI slots 2..3 -> sysvshm
    if "sysvshm" in tgt_map and "sysvshm" not in ref_map:
        tf = tgt_map["sysvshm"]
        rk2 = ref_map.get("__kabi_reserved2")
        rk3 = ref_map.get("__kabi_reserved3")
        if rk2 is None or rk3 is None:
            errors.append(
                f"target has 'sysvshm' ({tf.format_loc()}) but ref lacks __kabi_reserved2..3"
            )
        elif (
            rk3.offset == rk2.offset + rk2.size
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
                f"sysvshm NOT in KABI slots 2..3: target({tf.format_loc()}) vs "
                f"ref __kabi_reserved2({rk2.format_loc()}), __kabi_reserved3({rk3.format_loc()})"
            )

    # Verify every ref field (including __kabi_reserved4) has exact offset/size parity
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
    """Compare selinux_state: 0 offset diff on all ref fields; allow trailing 2-bool extension."""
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
    """Parse a kernel .config into {CONFIG_FOO: value} ('n' for explicitly unset)."""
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
    """Compare required KSU/GKI ABI config options between ref and target."""
    diffs: List[ConfigDiff] = []
    for opt in options:
        rv = ref_cfg.get(opt, "n")
        tv = target_cfg.get(opt, "n")
        diffs.append(ConfigDiff(option=opt, ref_val=rv, target_val=tv, ok=(rv == tv)))
    return diffs


def read_build_constants(common_dir: Path) -> Tuple[str, str]:
    """Read (BRANCH, KMI_GENERATION) from src/common/build.config.constants."""
    constants = common_dir / "build.config.constants"
    text = constants.read_text(encoding="utf-8")
    m_branch = re.search(r'^BRANCH="([^"]+)"', text, flags=re.M)
    m_gen = re.search(r'^KMI_GENERATION=(\d+)', text, flags=re.M)
    if not m_branch or not m_gen:
        raise ValueError(f"Could not parse BRANCH / KMI_GENERATION from {constants}")
    return m_branch.group(1), m_gen.group(1)


def parse_ksud_kmi(kernel_release: str) -> Optional[Tuple[str, str, Optional[str]]]:
    """Parse kernel.release using official ksud KMI regex.

    Returns (kmi_base, kmi_full, kmi_gen) e.g.
      '6.18.70-android17-6-4k' -> ('android17-6.18', 'android17-6.18-kg6', '6')
    or None if the release does not match ksud's regex.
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
    """Verify kernel.release matches ksud KMI regex and build.config.constants."""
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


def _build_probe(
    role: str,
    common_dir: Path,
    out_dir: Path,
    probe_dir: Path,
    env: Dict[str, str],
    jobs: int,
    config_script: Optional[Path] = None,
) -> Tuple[Path, Path, str]:
    """Configure, run prepare0, and compile abi_probe.o for either ref or target."""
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
    ]

    if role == "ref":
        _run_checked(make_base + ["gki_defconfig"], env=env, label="ref gki_defconfig")
    elif role == "target":
        assert config_script is not None
        tgt_env = dict(env)
        tgt_env["OP13_GKI_ABI"] = "1"
        _run_checked(
            ["bash", str(config_script), str(common_dir), str(out_dir)],
            env=tgt_env,
            label="target config_gki.sh (OP13_GKI_ABI=1)",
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

    krel_path = out_dir / "include/config/kernel.release"
    krel = krel_path.read_text(encoding="utf-8").strip() if krel_path.is_file() else ""
    return probe_obj, out_dir / ".config", krel


def run_compare_configs(
    common_dir: Path,
    config_script: Path,
    structs: Sequence[str],
    jobs: int,
    keep_temp: bool = False,
) -> Dict[str, object]:
    """Run fast header-probe ABI parity verification (gki_defconfig vs OP13_GKI_ABI=1)."""
    t0 = time.monotonic()
    env = build_toolchain_env(ROOT)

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
            )
            ref_obj, ref_cfg_path, ref_krel = f_ref.result()
            tgt_obj, tgt_cfg_path, tgt_krel = f_tgt.result()

        ref_layouts = run_pahole(ref_obj, structs, env=env)
        tgt_layouts = run_pahole(tgt_obj, structs, env=env)

        struct_diffs = [
            compare_struct_layout(ref_layouts.get(s), tgt_layouts.get(s), s)
            for s in structs
        ]

        ref_cfg = parse_dot_config(ref_cfg_path)
        tgt_cfg = parse_dot_config(tgt_cfg_path)
        config_diffs = compare_abi_configs(ref_cfg, tgt_cfg)

        branch, kmi_gen = read_build_constants(common_dir)
        krel_ok, krel_msg = check_kernel_release(tgt_krel, branch, kmi_gen)

        elapsed = time.monotonic() - t0
        all_ok = (
            all(d.ok for d in struct_diffs)
            and all(c.ok for c in config_diffs)
            and krel_ok
        )

        return {
            "mode": "compare-configs",
            "ok": all_ok,
            "elapsed_sec": round(elapsed, 2),
            "ref_kernel_release": ref_krel,
            "target_kernel_release": tgt_krel,
            "kmi_check": {"ok": krel_ok, "message": krel_msg},
            "structs": struct_diffs,
            "configs": config_diffs,
            "temp_dir": str(td) if keep_temp else None,
        }
    finally:
        if not keep_temp:
            tmp_ctx.cleanup()
        else:
            # Keep temp directory by detaching finalizer
            tmp_ctx._finalizer.detach()  # type: ignore[attr-defined]


def run_compare_vmlinux(
    vmlinux_ref: Path,
    vmlinux_target: Path,
    structs: Sequence[str],
    config_ref: Optional[Path] = None,
    config_target: Optional[Path] = None,
) -> Dict[str, object]:
    """Compare struct layouts directly between two vmlinux binaries via pahole."""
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
    """Format a human-readable verification report."""
    lines: List[str] = []
    mode = result["mode"]
    elapsed = result["elapsed_sec"]
    lines.append(f"=== GKI 6.18 ABI Parity Check ({mode}, {elapsed:.2f}s) ===")

    structs: List[StructDiff] = result["structs"]  # type: ignore[assignment]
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
                f"  [{status}] struct {sd.name:<16} {size_info:<24} "
                f"(fields: ref={sd.ref_field_count}, target={sd.target_field_count})"
            )
            for note in sd.notes:
                lines.append(f"         note: {note}")
            for err in sd.errors[:15]:
                lines.append(f"         DIFF: {err}")
            if len(sd.errors) > 15:
                lines.append(f"         ... ({len(sd.errors) - 15} more diffs omitted)")
        else:
            lines.append(f"  [{status}] struct {sd.name:<16} {size_info}")

    configs: List[ConfigDiff] = result["configs"]  # type: ignore[assignment]
    if configs:
        ok_cfgs = sum(1 for c in configs if c.ok)
        lines.append(f"\n[2] KSU/GKI ABI Config Parity: {ok_cfgs}/{len(configs)} PASS")
        for cd in configs:
            if verbose or not cd.ok:
                status = "PASS" if cd.ok else "FAIL"
                lines.append(
                    f"  [{status}] {cd.option:<32} ref={cd.ref_val} target={cd.target_val}"
                )

    kmi = result.get("kmi_check")
    if isinstance(kmi, dict):
        status = "PASS" if kmi["ok"] else "FAIL"
        lines.append(f"\n[3] ksud KMI Release Check: {status}")
        lines.append(f"  [{status}] {kmi['message']}")

    if result.get("temp_dir"):
        lines.append(f"\n(kept temp dir: {result['temp_dir']})")

    overall = "PASS" if result["ok"] else "FAIL"
    lines.append(f"\nOVERALL: {overall}")
    return "\n".join(lines)


def serialize_result_json(result: Dict[str, object]) -> str:
    """Serialize verification result to JSON."""
    payload = dict(result)
    payload["structs"] = [dataclasses.asdict(s) for s in result["structs"]]  # type: ignore[arg-type]
    payload["configs"] = [dataclasses.asdict(c) for c in result["configs"]]  # type: ignore[arg-type]
    return json.dumps(payload, indent=2)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify zero-byte GKI 6.18 struct layout and KMI/config parity."
    )
    parser.add_argument(
        "--compare-configs",
        action="store_true",
        help="Compare pure gki_defconfig vs OP13_GKI_ABI=1 via fast abi_probe.o (default).",
    )
    parser.add_argument(
        "--vmlinux-ref",
        type=Path,
        help="Path to reference GKI vmlinux binary (enables vmlinux comparison mode).",
    )
    parser.add_argument(
        "--vmlinux-target",
        type=Path,
        help="Path to target vmlinux binary (enables vmlinux comparison mode).",
    )
    parser.add_argument(
        "--config-ref",
        type=Path,
        help="Optional reference .config for --vmlinux-ref mode.",
    )
    parser.add_argument(
        "--config-target",
        type=Path,
        help="Optional target .config for --vmlinux-target mode.",
    )
    parser.add_argument(
        "--common",
        type=Path,
        default=DEFAULT_COMMON,
        help=f"Path to ACK 6.18 kernel source (default: {DEFAULT_COMMON}).",
    )
    parser.add_argument(
        "--config-script",
        type=Path,
        default=DEFAULT_CONFIG_SCRIPT,
        help=f"Path to config_gki.sh (default: {DEFAULT_CONFIG_SCRIPT}).",
    )
    parser.add_argument(
        "--structs",
        type=str,
        default=",".join(CRITICAL_STRUCTS),
        help="Comma-separated list of structs to compare.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=os.cpu_count() or 4,
        help="Total parallel build jobs for --compare-configs.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show per-config and per-struct details even on PASS.",
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Preserve temporary build directories in --compare-configs mode.",
    )

    args = parser.parse_args(argv)

    if bool(args.vmlinux_ref) ^ bool(args.vmlinux_target):
        parser.error("--vmlinux-ref and --vmlinux-target must be provided together")
    if args.compare_configs and args.vmlinux_ref:
        parser.error("--compare-configs cannot be combined with --vmlinux-ref/--vmlinux-target")

    structs = [s.strip() for s in args.structs.split(",") if s.strip()]
    if not structs:
        parser.error("--structs must specify at least one struct")

    if not shutil.which("pahole", path=build_toolchain_env(ROOT).get("PATH")):
        print("check_gki_abi: pahole not found on PATH", file=sys.stderr)
        return 2

    try:
        if args.vmlinux_ref and args.vmlinux_target:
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
