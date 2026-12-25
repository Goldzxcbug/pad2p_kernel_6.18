#!/usr/bin/env python3
"""op13-memcg-v2 与 ColorOS 16 SELinux 规则的宿主机验证测试。"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMMON = ROOT / "src/common"
PATCH_PATH = ROOT / "tools/patches/op13-memcg-v2.patch"
PREP_COMMON = ROOT / "tools/prep_common.sh"

PATCHED_EXISTING_FILES = [
    "init/Kconfig",
    "kernel/cgroup/Makefile",
    "fs/namei.c",
    "security/selinux/selinuxfs.c",
]


def extract_prep_common_py_block(text: str, marker: str) -> str:
    """提取与指定标记（marker）对应片段中的 python3 heredoc 正文。"""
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

        subprocess.run(["git", "apply", "--check", str(PATCH_PATH)], cwd=td, check=True)
        subprocess.run(["git", "apply", str(PATCH_PATH)], cwd=td, check=True)
        subprocess.run(["git", "apply", "--reverse", "--check", str(PATCH_PATH)], cwd=td, check=True)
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

        self.assertIn("config OP13_MEMCG_V2\n", kconfig)
        self.assertIn("depends on MEMCG && !MEMCG_V1\n", kconfig)
        self.assertIn("obj-$(CONFIG_OP13_MEMCG_V2) += op13_memcg_v2.o\n", makefile)

        self.assertIn("op13_memcg_v2_should_redirect(kname)", namei)
        self.assertIn("OP13_VENDOR_CGROUPS_TARGET", namei)
        self.assertIn("if (length > 0)\n\t\top13_memcg_v2_on_policy_load();", selinuxfs)
        self.assertIn("static_branch_unlikely(&op13_memcg_v2_redirect_key)", hdr)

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

    def test_embedded_vendor_cgroups_json_validity(self):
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

        cg2 = embedded_obj["Cgroups2"]
        self.assertEqual(cg2["Path"], "/sys/fs/cgroup")
        by_name = {c["Controller"]: c for c in cg2["Controllers"]}
        self.assertIn("freezer", by_name)
        self.assertIn("memory", by_name)
        mem = by_name["memory"]
        self.assertIs(mem["NeedsActivation"], True)
        self.assertEqual(mem["MaxActivationDepth"], 2)
        self.assertIs(mem["Optional"], True)

    def test_prep_common_sh_and_selinux_combinations(self):
        subprocess.run(["bash", "-n", str(PREP_COMMON)], check=True)
        prep = PREP_COMMON.read_text()

        self.assertIn("op13-memcg-v2", prep)
        self.assertIn("selinux_k618_patch_memcg_v2", prep)
        self.assertIn("selinux_k618_patch_hmbird", prep)

        hmbird_py = extract_prep_common_py_block(prep, "selinux_k618_patch_hmbird")
        memcg_py = extract_prep_common_py_block(prep, "selinux_k618_patch_memcg_v2")

        clean_services = subprocess.check_output(
            ["git", "-C", str(COMMON), "show", "HEAD:security/selinux/ss/services.c"]
        )

        combos = [
            ("memcg_v2_only_hmbird_off", [memcg_py], False, True),
            ("hmbird_then_memcg_v2", [hmbird_py, memcg_py], True, True),
            ("memcg_v2_then_hmbird", [memcg_py, hmbird_py], True, True),
        ]

        with tempfile.TemporaryDirectory() as td:
            for name, scripts, expect_hb, expect_mv2 in combos:
                with self.subTest(combo=name):
                    svc = Path(td) / f"{name}_services.c"
                    svc.write_bytes(clean_services)
                    for sc in scripts:
                        subprocess.run([sys.executable, "-I", "-c", sc, str(svc)], check=True)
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
                    self.assertIn("kvmalloc_array(nrules, sizeof(*rules), GFP_KERNEL)", out)
                    self.assertIn("kvfree(rules);", out)
                    self.assertIn("AVTAB_ALLOWED", out)
                    self.assertIn("cgroup_v2", out)
                    self.assertIn("vendor_configs_file", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
