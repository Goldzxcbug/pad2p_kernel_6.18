#!/usr/bin/env python3
"""OP13_GKI_ABI 与 check_gki_abi.py 的宿主机验证测试套件。

默认运行全部补丁/脚本/解析器/比对器/KMI 测试，以及耗时约 15 秒的实时
`--compare-configs` 头文件探针 ABI 一致性校验。
传入 `--fast`（或设置 SKIP_COMPARE_CONFIGS=1）仅运行 <1 秒的宿主机单元与静态契约测试；
传入 `--full` 显式要求执行实时校验。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
COMMON = ROOT / "src/common"
PATCH_PATH = TOOLS_DIR / "patches/sysvipc-kabi.patch"
PREP_COMMON = TOOLS_DIR / "prep_common.sh"
CONFIG_GKI = TOOLS_DIR / "config_gki.sh"
BUILD_GKI = ROOT / "scripts/build_gki.sh"
CHECK_GKI_ABI = TOOLS_DIR / "check_gki_abi.py"
VMLINUX_OUT = ROOT / "out/gki/vmlinux"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_gki_abi as abi  # noqa: E402

RUN_COMPARE_CONFIGS = os.environ.get("SKIP_COMPARE_CONFIGS", "0") != "1"


def _strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


class TestSysvipcKabiPatch(unittest.TestCase):
    def _apply_patch_to_head(self) -> Path:
        td = Path(tempfile.mkdtemp(prefix="op13_sysvipc_kabi_test_"))
        self.addCleanup(shutil.rmtree, td, True)

        for rel in ("include/linux/sched.h", "include/linux/shm.h", "ipc/shm.c"):
            dst = td / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            data = subprocess.check_output(
                ["git", "-C", str(COMMON), "show", f"HEAD:{rel}"]
            )
            dst.write_bytes(data)

        subprocess.run(
            ["git", "apply", "--check", str(PATCH_PATH)],
            cwd=td,
            check=True,
        )
        subprocess.run(
            ["git", "apply", str(PATCH_PATH)],
            cwd=td,
            check=True,
        )
        subprocess.run(
            ["git", "apply", "--reverse", "--check", str(PATCH_PATH)],
            cwd=td,
            check=True,
        )
        return td / "include/linux/sched.h"

    def test_patch_exists_applies_and_reverses_cleanly(self) -> None:
        self.assertTrue(PATCH_PATH.is_file(), f"Missing {PATCH_PATH}")
        sched_h = self._apply_patch_to_head()
        text = sched_h.read_text(encoding="utf-8")

        # 位于 nameidata 与 fs 之间的结构体中部 sysvsem/sysvshm 必须被移除或注释
        mid_m = re.search(
            r"struct\s+nameidata\s+\*nameidata;(.*?)struct\s+fs_struct\s+\*fs;",
            text,
            flags=re.S,
        )
        self.assertIsNotNone(mid_m, "Could not locate nameidata..fs section in task_struct")
        mid_active = _strip_c_comments(mid_m.group(1))
        self.assertNotIn("sysvsem", mid_active, "Mid-struct sysvsem must be removed/commented")
        self.assertNotIn("sysvshm", mid_active, "Mid-struct sysvshm must be removed/commented")

        # task_struct 内的 KABI 槽位 1..3 区域（紧接 l1d_flush_kill 之后、CONFIG_RV 之前）
        kabi_m = re.search(
            r"struct\s+callback_head\s+l1d_flush_kill;(.*?)#ifdef\s+CONFIG_RV",
            text,
            flags=re.S,
        )
        self.assertIsNotNone(kabi_m, "Could not locate task_struct ANDROID_KABI_RESERVE block")
        kabi_block = _strip_c_comments(kabi_m.group(1))

        self.assertRegex(
            kabi_block,
            r"ANDROID_KABI_USE\(\s*1\s*,\s*struct\s+sysv_sem\s+sysvsem\s*\)\s*;",
            "Slot 1 must use ANDROID_KABI_USE(1, struct sysv_sem sysvsem)",
        )
        self.assertRegex(
            kabi_block,
            r"ANDROID_KABI_USE\(\s*2\s*,\s*struct\s+sysv_shm\s*\*sysvshm\s*\)\s*;",
            "Slot 2 must use single-slot ANDROID_KABI_USE(2, struct sysv_shm *sysvshm) for stable CRC",
        )
        self.assertNotIn(
            "_ANDROID_KABI_REPLACE",
            kabi_block,
            "Merged 2-slot _ANDROID_KABI_REPLACE breaks gendwarfksyms --stable CRC",
        )
        # 槽位 3 与 4 必须保持原样，作为纯 ANDROID_KABI_RESERVE(3) / (4)
        for slot in (3, 4):
            self.assertRegex(
                kabi_block,
                rf"(?m)^\s*ANDROID_KABI_RESERVE\(\s*{slot}\s*\)\s*;\s*$",
                f"ANDROID_KABI_RESERVE({slot}) must remain reserved",
            )
            self.assertNotIn(f"ANDROID_KABI_USE({slot}", kabi_block)
        # 非 SYSVIPC 的 #else 分支必须保留槽位 1..3
        else_m = re.search(r"#else(.*?)#endif", kabi_block, flags=re.S)
        self.assertIsNotNone(else_m, "Expected #else branch preserving ANDROID_KABI_RESERVE(1..3)")
        for slot in (1, 2, 3):
            self.assertIn(f"ANDROID_KABI_RESERVE({slot});", else_m.group(1))


class TestScriptsAndKmiContracts(unittest.TestCase):
    def test_prep_common_sysvipc_kabi_and_stamp_validation(self) -> None:
        subprocess.run(["bash", "-n", str(PREP_COMMON)], check=True)
        text = PREP_COMMON.read_text(encoding="utf-8")

        self.assertIn("sysvipc-kabi", text, "prep_common.sh must apply sysvipc-kabi patch")
        self.assertIn("op13-memcg-v2", text, "prep_common.sh must always apply op13-memcg-v2 patch")
        self.assertIn(".op13_prep_stamp", text, "prep_common.sh must use prep stamp for idempotency")
        self.assertIn("OP13_HMBIRD:-0", text, "prep_common.sh must default OP13_HMBIRD to 0")
        self.assertIn("OP13_STRICT_GKI", text, "prep_common.sh must support OP13_STRICT_GKI")
        self.assertIn("OP13_STRICT_GKI:-1", text, "prep_common.sh must default OP13_STRICT_GKI to 1")
        for sw in ("OP13_BBR3", "OP13_ADIOS", "OP13_AUTOFDO", "OP13_BACKPORTS"):
            self.assertIn(sw, text, f"prep_common.sh must support {sw}")
        self.assertIn("funnel_prepare", text, "prep_common.sh must preserve coresight-funnel PM prepare fix")
        self.assertIn("selinux_android_netlink_route", text, "selinux netlink flags must be outside struct selinux_state")
        self.assertIn("prep_logger.sh", text, "prep_common.sh must delegate OP13_LOGGER to prep_logger.sh")
        subprocess.run(["bash", "-n", str(TOOLS_DIR / "prep_logger.sh")], check=True)

        # 验证 OP13_STRICT_GKI=1 且 OP13_MEMCOMP=1 时会被拒绝
        for bad_env in (
            {"OP13_STRICT_GKI": "1", "OP13_MEMCOMP": "1"},
        ):
            env = dict(os.environ)
            env.update(bad_env)
            proc = subprocess.run(
                ["bash", str(PREP_COMMON)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, f"prep_common.sh unexpectedly succeeded with {bad_env}")

    def test_config_gki_and_build_gki_syntax_and_gki_abi_switches(self) -> None:
        for script in (CONFIG_GKI, BUILD_GKI, ROOT / "scripts/build.sh", ROOT / "scripts/env.sh"):
            subprocess.run(["bash", "-n", str(script)], check=True)

        cfg_text = CONFIG_GKI.read_text(encoding="utf-8")
        bld_text = BUILD_GKI.read_text(encoding="utf-8")

        self.assertIn("KMI_GENERATION", cfg_text)
        self.assertIn("android17-", cfg_text)
        self.assertNotIn("-d SCHED_CLASS_EXT", cfg_text, "OP13_HMBIRD=0 must not disable CONFIG_SCHED_CLASS_EXT")
        for key in (
            "SHADOW_CALL_STACK",
            "HARDENED_USERCOPY",
            "FORTIFY_SOURCE",
            "LIST_HARDENED",
            "UBSAN",
            "PREEMPT",
            "SCHED_PROXY_EXEC",
            "SCHED_CLASS_EXT",
            "OP13_MEMCG_V2",
        ):
            self.assertIn(key, cfg_text, f"config_gki.sh missing GKI ABI check for {key}")

        self.assertIn("android17-", bld_text)
        self.assertIn("CONFIG_SCHED_CLASS_EXT", bld_text)

        # config_gki.sh 必须拒绝 OP13_STRICT_GKI=1 且 OP13_MEMCOMP=1 的组合
        with tempfile.TemporaryDirectory(prefix="op13_cfg_guard_") as td:
            env = dict(os.environ)
            env.update({"OP13_STRICT_GKI": "1", "OP13_MEMCOMP": "1"})
            proc = subprocess.run(
                ["bash", str(CONFIG_GKI), str(COMMON), str(Path(td) / "out")],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, "config_gki.sh unexpectedly succeeded with STRICT_GKI=1 MEMCOMP=1")

        # 校验 .github/workflows/build.yml 的 1..10 输入顺序与默认值
        wf_text = (ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8")
        inputs_block = wf_text.split("    inputs:\n", 1)[1].split("\nconcurrency:", 1)[0]
        input_names = re.findall(r"^      ([a-z0-9_]+):$", inputs_block, flags=re.M)
        self.assertEqual(
            input_names,
            ["hmbird", "strict_gki", "memcomp", "kname", "ksu_lkm", "logger", "bbr3", "adios", "autofdo", "backports"],
        )
        self.assertIn("default: '-android17-6.18-kg6-Gold_Bug'", inputs_block)
        self.assertIn("OP13_HMBIRD:-0", (ROOT / "scripts/env.sh").read_text(encoding="utf-8"))

    def test_ksud_kmi_regex_and_build_constants(self) -> None:
        branch, kmi_gen = abi.read_build_constants(COMMON)
        self.assertEqual(branch, "android17-6.18")
        self.assertEqual(kmi_gen, "6")

        parsed = abi.parse_ksud_kmi("6.18.70-android17-6.18-kg6-Gold_Bug")
        self.assertEqual(parsed, ("android17-6.18", "android17-6.18-kg6", "6"))

        ok, msg = abi.check_kernel_release("6.18.70-android17-6.18-kg6-Gold_Bug", branch, kmi_gen)
        self.assertTrue(ok, msg)
        self.assertIn("android17-6.18-kg6", msg)

        ok_legacy, _ = abi.check_kernel_release("6.18.70-android17-6-Gold_bug", branch, kmi_gen)
        self.assertTrue(ok_legacy)

        ok_4k, _ = abi.check_kernel_release("6.18.70-android17-6-4k", branch, kmi_gen)
        self.assertTrue(ok_4k)

        ok_git, _ = abi.check_kernel_release("6.18.70-android17-6.18-kg6-Gold_Bug-g0123abcd", branch, kmi_gen)
        self.assertTrue(ok_git)

        # 非 GKI 自定义 release 必须无法通过 ksud KMI 正则
        self.assertIsNone(abi.parse_ksud_kmi("6.18.70-Gold_bug"))
        ok_bad, _ = abi.check_kernel_release("6.18.70-Gold_bug", branch, kmi_gen)
        self.assertFalse(ok_bad)

        # 错误的 KMI 代际必须校验失败
        ok_wrong_gen, _ = abi.check_kernel_release("6.18.70-android17-5-4k", branch, kmi_gen)
        self.assertFalse(ok_wrong_gen)


class TestCheckGkiAbiHelpers(unittest.TestCase):
    def test_parse_pahole_complex_constructs(self) -> None:
        sample = """
struct sample_struct {
	unsigned long              flags;                /*     0     8 */
	union {
		u64                preempt_count;        /*     8     8 */
		struct {
			u32        count;                /*     8     4 */
			u32        need_resched;         /*    12     4 */
		} preempt;                               /*     8     8 */
	};                                               /*     8     8 */
	unsigned int               flag_a:1;             /*    16: 0  4 */
	unsigned int               flag_b:3;             /*    16: 1  4 */
	unsigned int               :0;
	unsigned int               :4;                   /*    20: 0  4 */
	u64                        regs[31];             /*    24   248 */
	/* --- cacheline 4 boundary (256 bytes) was 16 bytes ago --- */
	void                       (*free_inode)(struct inode *); /*   272     8 */
	struct callback_head       rcu __attribute__((__aligned__(8))); /*   280    16 */
	union {
		struct {
		};                                       /*   296     0 */
		u64                __kabi_reserved1;     /*   296     8 */
	};                                               /*   296     8 */

	/* size: 304, cachelines: 5, members: 9 */
};
"""
        layouts = abi.parse_pahole_output(sample)
        self.assertIn("sample_struct", layouts)
        st = layouts["sample_struct"]
        self.assertEqual(st.size, 304)
        fmap = st.field_map()

        self.assertEqual(fmap["flags"].layout_key, (0, None, None, 8))
        self.assertEqual(fmap["preempt_count"].layout_key, (8, None, None, 8))
        self.assertEqual(fmap["preempt.count"].layout_key, (8, None, None, 4))
        self.assertEqual(fmap["preempt.need_resched"].layout_key, (12, None, None, 4))
        self.assertEqual(fmap["flag_a"].layout_key, (16, 0, 1, 4))
        self.assertEqual(fmap["flag_b"].layout_key, (16, 1, 3, 4))
        self.assertEqual(fmap["regs"].layout_key, (24, None, None, 248))
        self.assertEqual(fmap["free_inode"].layout_key, (272, None, None, 8))
        self.assertEqual(fmap["rcu"].layout_key, (280, None, None, 16))
        self.assertEqual(fmap["__kabi_reserved1"].layout_key, (296, None, None, 8))

    def test_compare_task_struct_kabi_sysvipc_mapping(self) -> None:
        ref = abi.StructLayout(
            name="task_struct",
            size=4736,
            fields=[
                abi.FieldInfo("pid", 1200, 4),
                abi.FieldInfo("fs", 2400, 8),
                abi.FieldInfo("__kabi_reserved1", 3488, 8),
                abi.FieldInfo("__kabi_reserved2", 3496, 8),
                abi.FieldInfo("__kabi_reserved3", 3504, 8),
                abi.FieldInfo("__kabi_reserved4", 3512, 8),
            ],
        )

        # 场景 1：_ANDROID_KABI_REPLACE 联合体（同时包含 sysvsem/sysvshm 与 __kabi_reserved1..3）
        tgt_union = abi.StructLayout(
            name="task_struct",
            size=4736,
            fields=[
                abi.FieldInfo("pid", 1200, 4),
                abi.FieldInfo("fs", 2400, 8),
                abi.FieldInfo("sysvsem", 3488, 8),
                abi.FieldInfo("__kabi_reserved1", 3488, 8),
                abi.FieldInfo("sysvshm", 3496, 16),
                abi.FieldInfo("__kabi_reserved2", 3496, 8),
                abi.FieldInfo("__kabi_reserved3", 3504, 8),
                abi.FieldInfo("__kabi_reserved4", 3512, 8),
            ],
        )
        diff_ok = abi.compare_struct_layout(ref, tgt_union, "task_struct")
        self.assertTrue(diff_ok.ok, diff_ok.errors)
        self.assertEqual(len(diff_ok.notes), 2)

        # 场景 2：直接槽位替换（target 中不再保留 __kabi_reserved1..3）
        tgt_direct = abi.StructLayout(
            name="task_struct",
            size=4736,
            fields=[
                abi.FieldInfo("pid", 1200, 4),
                abi.FieldInfo("fs", 2400, 8),
                abi.FieldInfo("sysvsem", 3488, 8),
                abi.FieldInfo("sysvshm", 3496, 16),
                abi.FieldInfo("__kabi_reserved4", 3512, 8),
            ],
        )
        diff_direct = abi.compare_struct_layout(ref, tgt_direct, "task_struct")
        self.assertTrue(diff_direct.ok, diff_direct.errors)

        # 场景 3：未打补丁的结构体中部 sysvsem/sysvshm 导致 fs 偏移 +24B，必须失败
        tgt_mid = abi.StructLayout(
            name="task_struct",
            size=4760,
            fields=[
                abi.FieldInfo("pid", 1200, 4),
                abi.FieldInfo("sysvsem", 2400, 8),
                abi.FieldInfo("sysvshm", 2408, 16),
                abi.FieldInfo("fs", 2424, 8),
                abi.FieldInfo("__kabi_reserved1", 3512, 8),
                abi.FieldInfo("__kabi_reserved2", 3520, 8),
                abi.FieldInfo("__kabi_reserved3", 3528, 8),
                abi.FieldInfo("__kabi_reserved4", 3536, 8),
            ],
        )
        diff_bad = abi.compare_struct_layout(ref, tgt_mid, "task_struct")
        self.assertFalse(diff_bad.ok)
        self.assertTrue(any("sizeof(struct task_struct)" in e for e in diff_bad.errors))
        self.assertTrue(any("sysvsem NOT in KABI slot 1" in e for e in diff_bad.errors))

        # 场景 4：覆盖破坏 __kabi_reserved4 必须失败
        tgt_no_k4 = abi.StructLayout(
            name="task_struct",
            size=4736,
            fields=[
                abi.FieldInfo("pid", 1200, 4),
                abi.FieldInfo("fs", 2400, 8),
                abi.FieldInfo("sysvsem", 3488, 8),
                abi.FieldInfo("sysvshm", 3496, 16),
            ],
        )
        diff_no_k4 = abi.compare_struct_layout(ref, tgt_no_k4, "task_struct")
        self.assertFalse(diff_no_k4.ok)
        self.assertTrue(any("__kabi_reserved4" in e for e in diff_no_k4.errors))

    def test_compare_selinux_state_trailing_extension(self) -> None:
        ref = abi.StructLayout(
            name="selinux_state",
            size=112,
            fields=[
                abi.FieldInfo("enforcing", 0, 1),
                abi.FieldInfo("initialized", 1, 1),
                abi.FieldInfo("policycap", 2, 14),
                abi.FieldInfo("status_page", 16, 8),
                abi.FieldInfo("status_lock", 24, 40),
                abi.FieldInfo("policy", 64, 8),
                abi.FieldInfo("policy_mutex", 72, 40),
            ],
        )

        # 在末尾追加 android_netlink_route/getneigh（112 -> 120）必须通过并附带说明
        tgt_ext = abi.StructLayout(
            name="selinux_state",
            size=120,
            fields=list(ref.fields)
            + [
                abi.FieldInfo("android_netlink_route", 112, 1),
                abi.FieldInfo("android_netlink_getneigh", 113, 1),
            ],
        )
        d_ok = abi.compare_struct_layout(ref, tgt_ext, "selinux_state")
        self.assertTrue(d_ok.ok, d_ok.errors)
        self.assertTrue(d_ok.notes)

        # 导致 status_page 发生偏移必须失败
        tgt_shifted = abi.StructLayout(
            name="selinux_state",
            size=120,
            fields=[
                abi.FieldInfo("enforcing", 0, 1),
                abi.FieldInfo("initialized", 1, 1),
                abi.FieldInfo("android_netlink_route", 2, 1),
                abi.FieldInfo("policycap", 3, 14),
                abi.FieldInfo("status_page", 24, 8),
                abi.FieldInfo("status_lock", 32, 40),
                abi.FieldInfo("policy", 72, 8),
                abi.FieldInfo("policy_mutex", 80, 40),
            ],
        )
        d_bad = abi.compare_struct_layout(ref, tgt_shifted, "selinux_state")
        self.assertFalse(d_bad.ok)
        self.assertTrue(any("status_page" in e for e in d_bad.errors))

    def test_compare_abi_configs(self) -> None:
        ref = {opt: "y" for opt in abi.REQUIRED_ABI_CONFIGS}
        ref["CONFIG_PREEMPT_LAZY"] = "n"
        ref["CONFIG_MEMCG_V1"] = "n"

        tgt_ok = dict(ref)
        diffs_ok = abi.compare_abi_configs(ref, tgt_ok)
        self.assertTrue(all(d.ok for d in diffs_ok))

        tgt_bad = dict(ref)
        tgt_bad["CONFIG_SHADOW_CALL_STACK"] = "n"
        diffs_bad = abi.compare_abi_configs(ref, tgt_bad)
        bad_opts = [d.option for d in diffs_bad if not d.ok]
        self.assertEqual(bad_opts, ["CONFIG_SHADOW_CALL_STACK"])

    def test_pahole_real_vmlinux_smoke(self) -> None:
        if not VMLINUX_OUT.is_file():
            self.skipTest(f"{VMLINUX_OUT} not built")
        if not shutil.which("pahole"):
            self.skipTest("pahole not installed")

        layouts = abi.run_pahole(VMLINUX_OUT, abi.CRITICAL_STRUCTS)
        for s in abi.CRITICAL_STRUCTS:
            self.assertIn(s, layouts, f"Missing struct {s} from pahole output")
            self.assertGreater(layouts[s].size, 0)
            self.assertGreater(len(layouts[s].fields), 0)

    def test_abi_stg_parser_and_strict_contracts(self) -> None:
        stg = COMMON / "gki/aarch64/abi.stg"
        if not stg.is_file():
            self.skipTest(f"{stg} not present")
        syms = abi.parse_abi_stg_symbols(stg)
        self.assertGreater(len(syms), 10000)
        sizes = abi.parse_abi_stg_struct_sizes(
            stg,
            ("io_context", "inet_connection_sock", "sk_psock", "netns_mib", "rate_sample", "tcp_bbr_info", "request"),
        )
        self.assertEqual(sizes["io_context"], 88)
        self.assertEqual(sizes["inet_connection_sock"], 1496)
        self.assertEqual(sizes["sk_psock"], 456)
        self.assertEqual(sizes["netns_mib"], 112)
        self.assertEqual(sizes["rate_sample"], 72)
        self.assertEqual(sizes["tcp_bbr_info"], 20)
        self.assertEqual(sizes["request"], 280)

        env_text = (ROOT / "scripts/env.sh").read_text(encoding="utf-8")
        self.assertIn("KBUILD_GENDWARFKSYMS_STABLE=1", env_text)
        self.assertIn("OP13_STRICT_GKI=${OP13_STRICT_GKI:-1}", env_text)
        self.assertIn("can_dev|can|6lowpan|ieee802154|mac802154", env_text)

        cfg_text = CONFIG_GKI.read_text(encoding="utf-8")
        self.assertIn("STRICT_GKI=${OP13_STRICT_GKI:-1}", cfg_text)
        self.assertIn("NET_VENDOR_[A-Z0-9_]*", cfg_text)
        self.assertIn("CORESIGHT_TRBE", cfg_text)
        self.assertIn("NVME_HWMON", cfg_text)

        soc_text = (ROOT / "scripts/build_soc.sh").read_text(encoding="utf-8")
        self.assertIn(".config.soc", soc_text)
        boot_text = (ROOT / "scripts/build_bootimg.sh").read_text(encoding="utf-8")
        self.assertIn("--vmlinux-symvers", boot_text)
        self.assertIn("--modules-dir", boot_text)

        # 验证打包层 check_stg 在 strict 模式下要求零白名单、零缺失，且能正确解析 .ko 导出
        with tempfile.TemporaryDirectory(prefix="op13_stg_packed_") as td:
            td_p = Path(td)
            fake_stg = td_p / "abi.stg"
            fake_stg.write_text(
                'elf_symbol {\n  id: 0x1\n  name: "module_layout"\n  crc: 0xee9c6aa0\n}\n'
                'elf_symbol {\n  id: 0x2\n  name: "coresight_register"\n  crc: 0x12345678\n}\n',
                encoding="utf-8",
            )
            fake_vm = td_p / "vmlinux.symvers"
            fake_vm.write_text("0xee9c6aa0\tmodule_layout\tvmlinux\tEXPORT_SYMBOL\t\n", encoding="utf-8")
            empty_mods = td_p / "mods"
            empty_mods.mkdir()
            res_strict_miss = abi.run_check_stg(
                abi_stg=fake_stg,
                strict=True,
                vmlinux_symvers=fake_vm,
                modules_dir=empty_mods,
            )
            self.assertFalse(res_strict_miss["ok"])
            self.assertEqual(res_strict_miss["stg_symbols"]["missing_allowed_count"], 0)
            self.assertEqual(res_strict_miss["stg_symbols"]["missing_unexpected_count"], 1)

    def test_compare_configs_full_abi_parity(self) -> None:
        if not RUN_COMPARE_CONFIGS:
            self.skipTest("Skipped live --compare-configs (--fast / SKIP_COMPARE_CONFIGS=1)")
        if not shutil.which("pahole", path=abi.build_toolchain_env(ROOT).get("PATH")):
            self.skipTest("pahole not installed")

        # 验证 HMBird II（OP13_HMBIRD=1）与纯 WALT（OP13_HMBIRD=0）均保持 100% 核心 GKI ABI 一致。
        for hmbird in ("1", "0"):
            with self.subTest(OP13_HMBIRD=hmbird):
                result = abi.run_compare_configs(
                    common_dir=COMMON,
                    config_script=CONFIG_GKI,
                    structs=abi.CRITICAL_STRUCTS,
                    jobs=os.cpu_count() or 4,
                    extra_env={"OP13_HMBIRD": hmbird},
                )
                report = abi.format_report(result, verbose=True)
                self.assertTrue(result["ok"], f"GKI ABI parity check failed (OP13_HMBIRD={hmbird}):\n{report}")

    def test_compare_configs_strict_gki_parity(self) -> None:
        if not RUN_COMPARE_CONFIGS:
            self.skipTest("Skipped live --compare-configs (--fast / SKIP_COMPARE_CONFIGS=1)")
        if not shutil.which("pahole", path=abi.build_toolchain_env(ROOT).get("PATH")):
            self.skipTest("pahole not installed")

        # 仅当 src/common 未打入非 strict 补丁（如 BBRv3）时可实测全部 26 结构体 + module_layout=0xee9c6aa0
        icsk = (COMMON / "include/net/inet_connection_sock.h").read_text(encoding="utf-8")
        if "ICSK_CA_PRIV_SIZE      (144)" in icsk:
            self.skipTest("src/common currently has non-strict BBRv3 patch applied; run OP13_STRICT_GKI=1 prep_common.sh to verify strict parity")

        result = abi.run_compare_configs(
            common_dir=COMMON,
            config_script=CONFIG_GKI,
            structs=abi.ALL_STRICT_STRUCTS,
            jobs=os.cpu_count() or 4,
            strict=True,
            extra_env={"OP13_STRICT_GKI": "1", "OP13_HMBIRD": "1"},
        )
        report = abi.format_report(result, verbose=True)
        self.assertTrue(result["ok"], f"Strict GKI ABI parity check failed:\n{report}")
        ml = result["module_layout_check"]
        self.assertEqual(ml["target"], f"0x{abi.EXPECTED_GOOGLE_MODULE_LAYOUT_CRC:08x}")


if __name__ == "__main__":
    filtered_argv = [sys.argv[0]]
    for arg in sys.argv[1:]:
        if arg == "--fast":
            RUN_COMPARE_CONFIGS = False
        elif arg == "--full":
            RUN_COMPARE_CONFIGS = True
        else:
            filtered_argv.append(arg)
    unittest.main(argv=filtered_argv)
