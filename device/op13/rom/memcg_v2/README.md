# ColorOS 16 Cgroup v2 Memory Controller (`OP13_MEMCG_V2=1`)

## Boot-Image-Only Automatic Support (No ROM / Overlay Required)

Building with `OP13_MEMCG_V2=1` switches the kernel to pure GKI 6.18 cgroup v2 memory controller mode (`CONFIG_MEMCG=y`, `CONFIG_MEMCG_V1=n`, `CONFIG_OP13_MEMCG_V2=y`).

ColorOS 16 ROMs originally shipped for cgroup v1 memcg (such as OPD2413) do **not** require any `/vendor`, `/system`, or `/product` partition edits because the kernel includes an automatic early-boot compatibility bridge (`kernel/cgroup/op13_memcg_v2.c`) and SELinux policydb compatibility patch (`tools/prep_common.sh`):

1. **Missing `/vendor/etc/cgroups.json` redirect**: Immediately after `init` loads SELinux policy (`/sys/fs/selinux/load`), if `/vendor/etc/cgroups.json` does not exist, the kernel stages OnePlus 16's `Cgroups2` config at `/dev/.op13_memcg_v2/vendor_cgroups.json` (labeled `u:object_r:vendor_configs_file:s0`) and enables a `static_branch` hook in `getname_flags()` so `libprocessgroup` / `init` loads the `memory` v2 controller (`NeedsActivation: true`, `MaxActivationDepth: 2`, `Optional: true`). If a ROM already ships `/vendor/etc/cgroups.json`, the redirect is skipped automatically.
2. **Subtree activation & permissions**: Ensures `+memory` is enabled in `/sys/fs/cgroup/cgroup.subtree_control` and `/sys/fs/cgroup/apps/cgroup.subtree_control`, creates `/sys/fs/cgroup/apps/inactive_apps`, and applies `system:system` (`0775`, plus `0666` on `/sys/fs/cgroup/memory.force_shrink_file`) across HybridSwap/memcg v2 `memory.*` interfaces.
3. **Unmounted `/dev/memcg` cleanup**: Safely removes an unmounted empty `/dev/memcg` tmpfs placeholder created by legacy `init.rc` (never touching real cgroup mounts or non-empty directories).
4. **HybridSwap v2 fallback**: If HybridSwap cftypes are registered on `/sys/fs/cgroup` and userspace did not initialize `/sys/fs/cgroup/memory.name` within 20s of policy load, applies OnePlus 16's standard HybridSwap v2 defaults without overwriting any userspace-populated configuration.
5. **SELinux policydb compatibility**: Mirrors all `AVTAB_ALLOWED` `cgroup` `dir`/`file` rules to `cgroup_v2` at policy load time so closed-source ColorOS services (`nandswap`, `osense`, `athena`, `lmkd`, `system_server`, `init`, etc.) retain full access on `/sys/fs/cgroup`.

## On-Device Verification

```sh
# 1. Kernel bridge status (all active fields should be 1 once booted)
cat /sys/kernel/op13_memcg_v2/status

# 2. Verify cgroup v2 memory controller is active in root and apps
cat /sys/fs/cgroup/cgroup.controllers
cat /sys/fs/cgroup/cgroup.subtree_control
cat /sys/fs/cgroup/apps/cgroup.subtree_control

# 3. Verify Android init / libprocessgroup generated v2 memory cgroup info
cat /dev/cgroup_info/cgroup.rc

# 4. Verify lmkd / libprocessgroup / kernel bridge logs
dmesg | grep -iE 'op13_memcg_v2|memcg v2'
logcat -d | grep -iE 'libprocessgroup|lmkd|cgroup'

# 5. Optional: activate memory controller for Droidspaces container subtree
echo 1 > /sys/kernel/op13_memcg_v2/enable_droidspaces_memory
cat /sys/fs/cgroup/droidspaces/cgroup.subtree_control
```

## Optional KernelSU / Userspace Reference Files

The files in this directory are **not** required when running `OP13_MEMCG_V2=1`, but are provided for ROM verification or optional KernelSU overlays:

- `vendor_cgroups.json`: Reference OnePlus 16 `/vendor/etc/cgroups.json`.
- `task_profiles.v2.reference.json`: Reference v2 `memory` attributes (`MemLimit` -> `memory.max`, `MemSoftLimit` -> `memory.low`, `MemEvents`, `MemStats`, `MemHigh`, `SwapMax`, `SystemMemoryProcess`) for auditing `/system/etc/task_profiles.json`.
- `init.oplus.nandswap.v2.rc`: Reference v2 `post-fs-data` / `boot_completed` init actions for `/sys/fs/cgroup/{,system/,apps/,apps/inactive_apps/}memory.*`.
- `patch_nandswap_sh.sh`: Helper script to generate a mountpoint-aware `/product/bin/init.oplus.nandswap.sh` overlay for KernelSU without the empty-`/dev/memcg` trap:
  ```sh
  sh patch_nandswap_sh.sh /product/bin/init.oplus.nandswap.sh \
      /data/adb/modules/op13_memcg_v2/system/product/bin/init.oplus.nandswap.sh
  ```
