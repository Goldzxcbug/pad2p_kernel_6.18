#!/usr/bin/env python3
"""Host-side verification tests for OP13_MEMCG_V2 (Stage 4)."""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMMON = ROOT / "src/common"
PATCH_PATH = ROOT / "tools/patches/op13-memcg-v2.patch"
PREP_COMMON = ROOT / "tools/prep_common.sh"
ROM_DIR = ROOT / "device/op13/rom/memcg_v2"
OP16_CGROUPS = ROOT / "out/pyb110-17.0.0.155-cgroup/vendor/etc/cgroups.json"

PATCHED_EXISTING_FILES = [
    "init/Kconfig",
    "kernel/cgroup/Makefile",
    "fs/namei.c",
    "security/selinux/selinuxfs.c",
]


def extract_prep_common_py_block(text: str, marker: str) -> str:
    """Extract the python3 heredoc body belonging to a section matching marker."""
    idx = text.index(marker)
    sub = text[idx:]
    m = re.search(r"python3 -I - \"\$SS\" <<'PY'\n(.*?)\nPY\n", sub, re.S)
    assert m is not None, f"Could not extract python3 heredoc for {marker}"
    return m.group(1)


class TestOp13MemcgV2(unittest.TestCase):
    def _apply_patch_in_temp(self, source_mode: str) -> Path:
        td = Path(tempfile.mkdtemp(prefix="op13_memcg_v2_test_"))
        self.addCleanup(shutil.rmtree, td, True)

        for rel in PATCHED_EXISTING_FILES:
            dst = td / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if source_mode == "head":
                data = subprocess.check_output(
                    ["git", "-C", str(COMMON), "show", f"HEAD:{rel}"]
                )
            elif source_mode == "worktree":
                data = (COMMON / rel).read_bytes()
            else:
                raise ValueError(source_mode)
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
        return td

    def test_patch_applies_cleanly_to_head(self):
        self.assertTrue(PATCH_PATH.is_file(), f"Missing {PATCH_PATH}")
        td = self._apply_patch_in_temp("head")
        self.assertTrue((td / "include/linux/op13_memcg_v2.h").is_file())
        self.assertTrue((td / "kernel/cgroup/op13_memcg_v2.c").is_file())

    def test_patch_applies_cleanly_to_worktree(self):
        if (COMMON / "kernel/cgroup/op13_memcg_v2.c").exists():
            self.skipTest("op13-memcg-v2.patch already applied in src/common")
        self._apply_patch_in_temp("worktree")

    def test_patch_linux_618_api_contracts(self):
        td = self._apply_patch_in_temp("head")
        kconfig = (td / "init/Kconfig").read_text()
        makefile = (td / "kernel/cgroup/Makefile").read_text()
        namei = (td / "fs/namei.c").read_text()
        selinuxfs = (td / "security/selinux/selinuxfs.c").read_text()
        hdr = (td / "include/linux/op13_memcg_v2.h").read_text()
        src = (td / "kernel/cgroup/op13_memcg_v2.c").read_text()

        # Kconfig & Makefile
        self.assertIn("config OP13_MEMCG_V2\n", kconfig)
        self.assertIn("depends on MEMCG && !MEMCG_V1\n", kconfig)
        self.assertIn("obj-$(CONFIG_OP13_MEMCG_V2) += op13_memcg_v2.o\n", makefile)

        # Hooks
        self.assertIn("op13_memcg_v2_should_redirect(kname)", namei)
        self.assertIn("OP13_VENDOR_CGROUPS_TARGET", namei)
        self.assertIn("if (length > 0)\n\t\top13_memcg_v2_on_policy_load();", selinuxfs)
        self.assertIn("static_branch_unlikely(&op13_memcg_v2_redirect_key)", hdr)

        # Linux 6.18 VFS/cred APIs (must NOT use removed <6.18 helpers)
        for forbidden in ("kern_path_create", "done_path_create", "prepare_kernel_cred(NULL)"):
            self.assertNotIn(forbidden, src, f"Forbidden pre-6.18 API used: {forbidden}")
        for required in (
            "start_creating_path(",
            "end_creating_path(",
            "start_removing_path(",
            "end_removing_path(",
            "prepare_kernel_cred(&init_task)",
            "override_creds(",
            "revert_creds(",
            "vfs_mkdir(",
            "vfs_rmdir(",
            "vfs_setxattr(",
            "notify_change(",
            "kobject_create_and_add(",
            "sysfs_create_group(",
            "CGROUP_SUPER_MAGIC",
            "CGROUP2_SUPER_MAGIC",
            "enable_droidspaces_memory",
        ):
            self.assertIn(required, src, f"Missing required 6.18 API/symbol: {required}")

        for status_key in (
            "cgroups_json_redirect=",
            "root_memory_active=",
            "apps_memory_active=",
            "droidspaces_memory_active=",
            "hybridswap_cftypes=",
            "dev_memcg_cleaned=",
            "nandswap_fallback=",
            "perms_applied=",
        ):
            self.assertIn(status_key, src, f"Missing status sysfs key: {status_key}")

    def test_vendor_cgroups_json_validity_and_equality(self):
        ref_path = ROM_DIR / "vendor_cgroups.json"
        ref_obj = json.loads(ref_path.read_text())

        # Validate structure
        cg2 = ref_obj["Cgroups2"]
        self.assertEqual(cg2["Path"], "/sys/fs/cgroup")
        by_name = {c["Controller"]: c for c in cg2["Controllers"]}
        self.assertIn("freezer", by_name)
        self.assertIn("memory", by_name)
        mem = by_name["memory"]
        self.assertIs(mem["NeedsActivation"], True)
        self.assertEqual(mem["MaxActivationDepth"], 2)
        self.assertIs(mem["Optional"], True)

        # Extract embedded C string literal from patch and verify exact JSON equality
        td = self._apply_patch_in_temp("head")
        src = (td / "kernel/cgroup/op13_memcg_v2.c").read_text()
        m = re.search(
            r"static const char op13_vendor_cgroups_json\[\]\s*=\s*(.*?);",
            src,
            re.S,
        )
        self.assertIsNotNone(m, "Could not locate op13_vendor_cgroups_json in patch")
        parts = re.findall(r'"((?:\\.|[^"\\])*)"', m.group(1))
        self.assertTrue(parts, "No C string fragments extracted")
        embedded_raw = "".join(bytes(p, "utf-8").decode("unicode_escape") for p in parts)
        embedded_obj = json.loads(embedded_raw)
        self.assertEqual(embedded_obj, ref_obj)

        if OP16_CGROUPS.is_file():
            op16_obj = json.loads(OP16_CGROUPS.read_text())
            self.assertEqual(ref_obj, op16_obj)

    def test_reference_files(self):
        tp = json.loads((ROM_DIR / "task_profiles.v2.reference.json").read_text())
        attrs = {a["Name"]: a for a in tp["Attributes"]}
        for name in ("MemEvents", "MemStats", "MemHigh", "MemLimit", "MemSoftLimit", "SwapMax"):
            self.assertIn(name, attrs)
        self.assertEqual(attrs["MemLimit"]["FileV2"], "memory.max")
        self.assertEqual(attrs["MemSoftLimit"]["FileV2"], "memory.low")
        profiles = {p["Name"]: p for p in tp["Profiles"]}
        self.assertIn("SystemMemoryProcess", profiles)

        rc_text = (ROM_DIR / "init.oplus.nandswap.v2.rc").read_text()
        self.assertIn("write /sys/fs/cgroup/apps/cgroup.subtree_control \"+memory\"", rc_text)
        self.assertIn("/sys/fs/cgroup/apps/inactive_apps", rc_text)
        self.assertIn("chmod 0666 /sys/fs/cgroup/memory.force_shrink_file", rc_text)

        readme = (ROM_DIR / "README.md").read_text()
        self.assertIn("/sys/kernel/op13_memcg_v2/status", readme)
        self.assertIn("/dev/cgroup_info/cgroup.rc", readme)

    def test_patch_nandswap_sh_helper(self):
        helper = ROM_DIR / "patch_nandswap_sh.sh"
        self.assertTrue(helper.is_file())
        subprocess.run(["sh", "-n", str(helper)], check=True)

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # Case 1: OP16-style script with empty-dir trap
            op16_src = td_path / "op16.sh"
            op16_dst = td_path / "op16_out.sh"
            op16_src.write_text(
                "#!/system/bin/sh\n"
                'memcg_root_path="/sys/fs/cgroup/"\n'
                'if [ -e "/dev/memcg/memory.stat" ] || [ -d "/dev/memcg" ]; then\n'
                '\tmemcg_root_path="/dev/memcg/"\n'
                "else\n"
                '\tmemcg_root_path="/sys/fs/cgroup/"\n'
                "fi\n"
            )
            subprocess.run(["sh", str(helper), str(op16_src), str(op16_dst)], check=True)
            out1 = op16_dst.read_text()
            self.assertNotIn('[ -d "/dev/memcg" ]', out1)
            self.assertIn('[ -e "/dev/memcg/memory.stat" ]', out1)
            self.assertTrue(bool(op16_dst.stat().st_mode & stat.S_IXUSR))

            # Case 2: Legacy OPD2413-style script with hardcoded /dev/memcg/
            legacy_src = td_path / "legacy.sh"
            legacy_dst = td_path / "legacy_out.sh"
            legacy_src.write_text(
                "#!/system/bin/sh\n"
                "if [ ! -e /dev/memcg/memory.stat ]; then\n"
                "\texit 0\n"
                "fi\n"
                "echo root > /dev/memcg/memory.name\n"
                "echo apps > /dev/memcg/apps/memory.name\n"
            )
            subprocess.run(["sh", str(helper), str(legacy_src), str(legacy_dst)], check=True)
            out2 = legacy_dst.read_text()
            self.assertIn("if [ -e /dev/memcg/memory.stat ]; then", out2)
            self.assertIn('memcg_root_path="/sys/fs/cgroup/"', out2)
            self.assertIn("${memcg_root_path}memory.name", out2)
            self.assertIn("${memcg_root_path}apps/memory.name", out2)

    def test_prep_common_sh_and_selinux_combinations(self):
        subprocess.run(["bash", "-n", str(PREP_COMMON)], check=True)
        prep = PREP_COMMON.read_text()

        # Verify flags and dirty-tree guards
        self.assertIn("MEMCG_V2=${OP13_MEMCG_V2:-0}", prep)
        self.assertIn("tools/patches/op13-memcg-v2.patch", prep)
        self.assertIn('elif [ -f "$C/kernel/cgroup/op13_memcg_v2.c" ]; then', prep)
        self.assertIn("elif [ \"$MEMCG_V2\" != 1 ] && grep -q 'selinux_k618_patch_memcg_v2' $SS; then", prep)

        hmbird_py = extract_prep_common_py_block(prep, "selinux_k618_patch_hmbird")
        memcg_py = extract_prep_common_py_block(prep, "selinux_k618_patch_memcg_v2")

        clean_services = subprocess.check_output(
            ["git", "-C", str(COMMON), "show", "HEAD:security/selinux/ss/services.c"]
        )

        # Test all combinations: (HMBIRD=1,MEMCG=0), (HMBIRD=0,MEMCG=1),
        # (HMBIRD=1,MEMCG=1), and reverse order (MEMCG then HMBIRD)
        combos = [
            ("hmbird_only", [hmbird_py], True, False),
            ("memcg_v2_only", [memcg_py], False, True),
            ("hmbird_then_memcg_v2", [hmbird_py, memcg_py], True, True),
            ("memcg_v2_then_hmbird", [memcg_py, hmbird_py], True, True),
        ]

        with tempfile.TemporaryDirectory() as td:
            for name, scripts, expect_hb, expect_mv2 in combos:
                with self.subTest(combo=name):
                    svc = Path(td) / f"{name}_services.c"
                    svc.write_bytes(clean_services)
                    for sc in scripts:
                        subprocess.run(
                            [sys.executable, "-I", "-c", sc, str(svc)],
                            check=True,
                        )
                    out = svc.read_text()
                    self.assertEqual(
                        out.count("static void selinux_k618_patch_hmbird("),
                        1 if expect_hb else 0,
                    )
                    self.assertEqual(
                        out.count("selinux_k618_patch_hmbird(&newpolicy->policydb);"),
                        1 if expect_hb else 0,
                    )
                    self.assertEqual(
                        out.count("static void selinux_k618_patch_memcg_v2("),
                        1 if expect_mv2 else 0,
                    )
                    self.assertEqual(
                        out.count("selinux_k618_patch_memcg_v2(&newpolicy->policydb);"),
                        1 if expect_mv2 else 0,
                    )
                    if expect_mv2:
                        self.assertIn("kvmalloc_array(nrules, sizeof(*rules), GFP_KERNEL)", out)
                        self.assertIn("kvfree(rules);", out)
                        self.assertIn("AVTAB_ALLOWED", out)
                        self.assertIn("cgroup_v2", out)
                        self.assertIn("vendor_configs_file", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
