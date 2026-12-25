#!/usr/bin/env python3
"""Host-side verification test suite for OP13_GKI_ABI and check_gki_abi.py.

By default runs all patch/script/parser/comparator/KMI tests plus the live
~15s `--compare-configs` header-probe ABI parity check.
Pass `--fast` (or set SKIP_COMPARE_CONFIGS=1) to run only the <1s host unit
and static contract tests. Pass `--full` to explicitly require the live check.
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

        sched_h = td / "include/linux/sched.h"
        sched_h.parent.mkdir(parents=True, exist_ok=True)
        data = subprocess.check_output(
            ["git", "-C", str(COMMON), "show", "HEAD:include/linux/sched.h"]
        )
        sched_h.write_bytes(data)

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
        return sched_h

    def test_patch_exists_applies_and_reverses_cleanly(self) -> None:
        self.assertTrue(PATCH_PATH.is_file(), f"Missing {PATCH_PATH}")
        sched_h = self._apply_patch_to_head()
        text = sched_h.read_text(encoding="utf-8")

        # Mid-struct sysvsem/sysvshm between nameidata and fs must be removed/commented
        mid_m = re.search(
            r"struct\s+nameidata\s+\*nameidata;(.*?)struct\s+fs_struct\s+\*fs;",
            text,
            flags=re.S,
        )
        self.assertIsNotNone(mid_m, "Could not locate nameidata..fs section in task_struct")
        mid_active = _strip_c_comments(mid_m.group(1))
        self.assertNotIn("sysvsem", mid_active, "Mid-struct sysvsem must be removed/commented")
        self.assertNotIn("sysvshm", mid_active, "Mid-struct sysvshm must be removed/commented")

        # KABI slot 1..3 block inside task_struct (right after l1d_flush_kill / before CONFIG_RV)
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
            r"_ANDROID_KABI_REPLACE\(\s*ANDROID_KABI_RESERVE\(\s*2\s*\)\s*;\s*"
            r"ANDROID_KABI_RESERVE\(\s*3\s*\)\s*,\s*struct\s+sysv_shm\s+sysvshm\s*\)\s*;",
            "Slots 2..3 must use _ANDROID_KABI_REPLACE for struct sysv_shm sysvshm",
        )
        # Slot 4 must stay untouched as plain ANDROID_KABI_RESERVE(4)
        self.assertRegex(
            kabi_block,
            r"(?m)^\s*ANDROID_KABI_RESERVE\(\s*4\s*\)\s*;\s*$",
            "ANDROID_KABI_RESERVE(4) must remain reserved",
        )
        self.assertNotIn("ANDROID_KABI_USE(4", kabi_block)
        # Non-SYSVIPC #else path must preserve slots 1..3
        else_m = re.search(r"#else(.*?)#endif", kabi_block, flags=re.S)
        self.assertIsNotNone(else_m, "Expected #else branch preserving ANDROID_KABI_RESERVE(1..3)")
        for slot in (1, 2, 3):
            self.assertIn(f"ANDROID_KABI_RESERVE({slot});", else_m.group(1))


class TestScriptsAndKmiContracts(unittest.TestCase):
    def test_prep_common_sysvipc_kabi_and_gki_abi_validation(self) -> None:
        subprocess.run(["bash", "-n", str(PREP_COMMON)], check=True)
        text = PREP_COMMON.read_text(encoding="utf-8")

        self.assertIn("sysvipc-kabi", text, "prep_common.sh must apply sysvipc-kabi patch")
        self.assertIn("OP13_GKI_ABI", text, "prep_common.sh must support OP13_GKI_ABI")
        self.assertIn("OP13_MEMCG_V2", text)
        self.assertIn("OP13_HMBIRD", text)

        # Verify OP13_GKI_ABI=1 rejects incompatible MEMCG_V2=0 or HMBIRD=0
        for bad_env in (
            {"OP13_GKI_ABI": "1", "OP13_MEMCG_V2": "0", "OP13_HMBIRD": "1"},
            {"OP13_GKI_ABI": "1", "OP13_MEMCG_V2": "1", "OP13_HMBIRD": "0"},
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
            self.assertNotEqual(
                proc.returncode,
                0,
                f"prep_common.sh unexpectedly succeeded with incompatible env {bad_env}",
            )

    def test_config_gki_and_build_gki_syntax_and_gki_abi_switches(self) -> None:
        subprocess.run(["bash", "-n", str(CONFIG_GKI)], check=True)
        subprocess.run(["bash", "-n", str(BUILD_GKI)], check=True)

        cfg_text = CONFIG_GKI.read_text(encoding="utf-8")
        bld_text = BUILD_GKI.read_text(encoding="utf-8")

        self.assertIn("OP13_GKI_ABI", cfg_text)
        self.assertIn("KMI_GENERATION", cfg_text)
        self.assertIn("android17-", cfg_text)
        for key in (
            "SHADOW_CALL_STACK",
            "HARDENED_USERCOPY",
            "FORTIFY_SOURCE",
            "LIST_HARDENED",
            "UBSAN",
            "PREEMPT",
            "SCHED_PROXY_EXEC",
        ):
            self.assertIn(key, cfg_text, f"config_gki.sh missing GKI ABI check for {key}")

        self.assertIn("OP13_GKI_ABI", bld_text)
        self.assertIn("android17-", bld_text)

        # config_gki.sh must also reject OP13_GKI_ABI=1 with MEMCG_V2=0 or HMBIRD=0
        with tempfile.TemporaryDirectory(prefix="op13_cfg_guard_") as td:
            for bad_env in (
                {"OP13_GKI_ABI": "1", "OP13_MEMCG_V2": "0", "OP13_HMBIRD": "1"},
                {"OP13_GKI_ABI": "1", "OP13_MEMCG_V2": "1", "OP13_HMBIRD": "0"},
            ):
                env = dict(os.environ)
                env.update(bad_env)
                proc = subprocess.run(
                    ["bash", str(CONFIG_GKI), str(COMMON), str(Path(td) / "out")],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                self.assertNotEqual(
                    proc.returncode,
                    0,
                    f"config_gki.sh unexpectedly succeeded with {bad_env}",
                )

    def test_ksud_kmi_regex_and_build_constants(self) -> None:
        branch, kmi_gen = abi.read_build_constants(COMMON)
        self.assertEqual(branch, "android17-6.18")
        self.assertEqual(kmi_gen, "6")

        parsed = abi.parse_ksud_kmi("6.18.70-android17-6-Gold_bug")
        self.assertEqual(parsed, ("android17-6.18", "android17-6.18-kg6", "6"))

        ok, msg = abi.check_kernel_release("6.18.70-android17-6-Gold_bug", branch, kmi_gen)
        self.assertTrue(ok, msg)
        self.assertIn("android17-6.18-kg6", msg)

        ok_4k, _ = abi.check_kernel_release("6.18.70-android17-6-4k", branch, kmi_gen)
        self.assertTrue(ok_4k)

        ok_git, _ = abi.check_kernel_release("6.18.70-android17-6-Gold_bug-g0123abcd", branch, kmi_gen)
        self.assertTrue(ok_git)

        # Custom non-GKI release must fail ksud KMI regex
        self.assertIsNone(abi.parse_ksud_kmi("6.18.70-Gold_bug"))
        ok_bad, _ = abi.check_kernel_release("6.18.70-Gold_bug", branch, kmi_gen)
        self.assertFalse(ok_bad)

        # Wrong KMI generation must fail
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

        # Case 1: _ANDROID_KABI_REPLACE union (both sysvsem/sysvshm AND __kabi_reserved1..3 present)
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

        # Case 2: direct slot replacement (no __kabi_reserved1..3 left in target)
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

        # Case 3: unpatched mid-struct sysvsem/sysvshm shifting fs by +24B MUST FAIL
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

        # Case 4: clobbering __kabi_reserved4 MUST FAIL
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

        # Appending android_netlink_route/getneigh at the end (112 -> 120) must PASS with note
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

        # Shifting status_page MUST FAIL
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

    def test_compare_configs_full_abi_parity(self) -> None:
        if not RUN_COMPARE_CONFIGS:
            self.skipTest("Skipped live --compare-configs (--fast / SKIP_COMPARE_CONFIGS=1)")
        if not shutil.which("pahole", path=abi.build_toolchain_env(ROOT).get("PATH")):
            self.skipTest("pahole not installed")

        result = abi.run_compare_configs(
            common_dir=COMMON,
            config_script=CONFIG_GKI,
            structs=abi.CRITICAL_STRUCTS,
            jobs=os.cpu_count() or 4,
        )
        report = abi.format_report(result, verbose=True)
        self.assertTrue(result["ok"], f"GKI ABI parity check failed:\n{report}")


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
