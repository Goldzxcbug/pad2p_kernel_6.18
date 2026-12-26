#!/bin/bash
# prep_common.sh: 对 ACK 6.18（src/common）应用本移植补丁、SELinux 兼容规则、NoMount/fgetpriority、
# 可选的 HMBird II hook 及兼容 ABI 的性能调优。
# 通过 src/common/.op13_prep_stamp 跳过重复打补丁，保留 Kbuild 增量缓存。
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
C=$ROOT/src/common
REF=$ROOT/ref_8550/kernel-6.18

LOGGER=${OP13_LOGGER:-0}
HMBIRD=${OP13_HMBIRD:-0}
STRICT_GKI=${OP13_STRICT_GKI:-1}
MEMCOMP=${OP13_MEMCOMP:-0}
_PERF_DEF=${OP13_PERF:-1}
BBR3=${OP13_BBR3:-$_PERF_DEF}
ADIOS=${OP13_ADIOS:-$_PERF_DEF}
AUTOFDO=${OP13_AUTOFDO:-$_PERF_DEF}
BACKPORTS=${OP13_BACKPORTS:-$_PERF_DEF}
export OP13_BBR3=$BBR3 OP13_ADIOS=$ADIOS OP13_AUTOFDO=$AUTOFDO OP13_BACKPORTS=$BACKPORTS OP13_MEMCOMP=$MEMCOMP OP13_STRICT_GKI=$STRICT_GKI
if [ "$STRICT_GKI" = 1 ] && [ "$MEMCOMP" = 1 ]; then
	echo "prep_common: OP13_STRICT_GKI=1 cannot be combined with OP13_MEMCOMP=1" >&2
	exit 1
fi
echo "prep_common: logger=$LOGGER, hmbird=$HMBIRD, strict_gki=$STRICT_GKI, bbr3=$BBR3, adios=$ADIOS, autofdo=$AUTOFDO, backports=$BACKPORTS, memcomp=$MEMCOMP, memcg=v2, gki-abi=on"

# 计算确定性准备印记：选项与补丁未变时跳过重复应用（避免非幂等补丁报错并保留头文件 mtime 以利 Kbuild 缓存）。
STAMP=$(python3 -I - "$ROOT" "$C" "$LOGGER" "$HMBIRD" "$STRICT_GKI" "$MEMCOMP" "$BBR3" "$ADIOS" "$AUTOFDO" "$BACKPORTS" <<'PY'
import glob, hashlib, os, subprocess, sys

root, cdir, logger, hmbird, strict_gki, memcomp, bbr3, adios, autofdo, backports = sys.argv[1:11]
h = hashlib.sha256()
h.update(
    f"logger={logger}\nhmbird={hmbird}\nstrict_gki={strict_gki}\nmemcomp={memcomp}\n"
    f"bbr3={bbr3}\nadios={adios}\nautofdo={autofdo}\nbackports={backports}\n".encode()
)

def git_head(path):
    if not os.path.isdir(path):
        return "missing"
    r = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else "nogit"

for repo in (cdir, f"{root}/src/nomount", f"{root}/src/fgetpriority"):
    h.update(f"{os.path.basename(repo)}={git_head(repo)}\n".encode())
if hmbird == "1":
    h.update(f"hmbird_repo={git_head(f'{root}/src/hmbird')}\n".encode())

files = [f"{root}/tools/prep_common.sh", f"{root}/tools/prep_logger.sh", f"{root}/tools/perf_tune.py"]
for pat in ("tools/patches/*.patch", "perf/patches/*.patch", "perf/strict/*.patch", "perf/backports/*.patch", "perf/memcomp/*.patch"):
    files.extend(sorted(glob.glob(f"{root}/{pat}")))
for p in files:
    if os.path.isfile(p):
        h.update(os.path.relpath(p, root).encode() + b"\0")
        h.update(open(p, "rb").read() + b"\0")
print(h.hexdigest())
PY
)
STAMP_FILE=$C/.op13_prep_stamp
if [ -f "$STAMP_FILE" ]; then
	if [ -z "$(git -C "$C" status --porcelain)" ]; then
		rm -f "$STAMP_FILE"
	elif [ "$(cat "$STAMP_FILE")" = "$STAMP" ]; then
		echo "prep_common: src/common already prepared (${STAMP:0:12}), skipping"
		exit 0
	elif [ "${OP13_AUTO_RESET:-0}" = 1 ]; then
		echo "prep_common: options/patches changed, resetting src/common (OP13_AUTO_RESET=1)"
		git -C "$C" checkout -- .
		git -C "$C" clean -fd
		rm -f "$STAMP_FILE"
	else
		echo "prep_common: src/common was prepared with different options or patches; run 'bash scripts/build.sh --reset-common' or reset src/common first" >&2
		exit 1
	fi
fi

# 反向移植模块化 Rust binderfs 所需的 IPC 符号导出。
IPC_EXPORTS=$ROOT/tools/patches/ipc-export-binderfs.patch
if ! git -C "$C" apply --reverse --check "$IPC_EXPORTS" 2>/dev/null; then
	git -C "$C" apply "$IPC_EXPORTS"
fi
git -C "$C" apply --reverse --check "$IPC_EXPORTS"

# 核心兼容性补丁（始终应用）：
# - netd-bpf-array / keep-bpf-default：兼容 Android 16 NetBpfLoad/netd
# - erhai-uart：在互联链路建立前禁用 OPD2413 未使用的调试 UART
# - ds-sched-core：Droidspaces 调度器与 CGv2/CGv1 内存保护 hook
# - sysvipc-kabi：将 CONFIG_SYSVIPC 字段放入 task_struct 的 ANDROID_KABI_RESERVE(1..2)（单槽指针，严格保持 KMI CRC）
# - op13-memcg-v2：仅在 boot 镜像侧生效的 ColorOS 16 cgroup v2 内存控制器桥接
# - scx-proxy-exec-race：修复 sched_ext 跨核迁移锁切换窗口与 SCHED_PROXY_EXEC 并发运行导致双核同栈 FPAC 崩溃
for patch in netd-bpf-array keep-bpf-default erhai-uart ds-sched-core sysvipc-kabi op13-memcg-v2 scx-proxy-exec-race; do
	patch_file="$ROOT/tools/patches/$patch.patch"
	if ! git -C "$C" apply --reverse --check "$patch_file" 2>/dev/null; then
		git -C "$C" apply --check "$patch_file" || { echo "prep_common: $patch.patch does not apply"; exit 1; }
		git -C "$C" apply "$patch_file"
		echo "patch: $patch.patch applied"
	fi
	git -C "$C" apply --reverse --check "$patch_file"
done

# 在 /proc/config.gz（config_data）中将 CONFIG_IP6_NF_NAT=y 伪装为 n，既保留内核内置 IPv6 NAT，
# 又避免 Android VINTF 检查弹出 "There's an internal problem with your device" 警告。
KM=$C/kernel/Makefile
if ! grep -q 'op13: hide CONFIG_IP6_NF_NAT in config_data' "$KM"; then
	python3 -I - "$KM" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = "$(obj)/config_data: $(KCONFIG_CONFIG) FORCE\n\t$(call filechk,cat)\n"
new = (
	"$(obj)/config_data: $(KCONFIG_CONFIG) FORCE\n"
	"\t$(call filechk,cat)\n"
	"\t@# op13: hide CONFIG_IP6_NF_NAT in config_data for VINTF compatibility\n"
	"\t$(Q)sed -i 's/^CONFIG_IP6_NF_NAT=y$$/CONFIG_IP6_NF_NAT=n/' $@\n"
)
assert t.count(old) == 1, "kernel/Makefile config_data anchor"
open(p, "w").write(t.replace(old, new, 1))
PY
	grep -q 'op13: hide CONFIG_IP6_NF_NAT in config_data' "$KM" || { echo "config_data hide: edit failed"; exit 1; }
	echo "kernel/Makefile: hide CONFIG_IP6_NF_NAT in /proc/config.gz for VINTF"
fi

# 显示驱动需要内置 DP/HDCP/HDMI 辅助模块及 bridge connector
KG=$C/init/Kconfig.gki
if ! grep -q 'select DRM_DISPLAY_HELPER' $KG; then
	sed -i 's/^\tselect DRM_CLIENT if (DRM)$/\tselect DRM_CLIENT if (DRM)\n\tselect DRM_DISPLAY_HELPER if (DRM)\n\tselect DRM_DISPLAY_DP_HELPER if (DRM)\n\tselect DRM_DISPLAY_HDCP_HELPER if (DRM)\n\tselect DRM_DISPLAY_HDMI_HELPER if (DRM)\n\tselect DRM_BRIDGE_CONNECTOR if (DRM)/' $KG
	grep -q 'select DRM_DISPLAY_HELPER' $KG || { echo "display helpers: edit failed"; exit 1; }
	echo "display helpers added to GKI_HIDDEN_DRM_CONFIGS"
fi

# 6.18.70 传给 rustc 的两个不稳定选项仅 Android 定制编译器支持（1.91.1.p5，bazel/constants.scl），
# 标准 rustup 发行版无法识别并会在编译 rust/core.o 时报 "unknown unstable option"。它们仅用于省略 Rust
# 符号名中的哈希，移除后与 6.18.68 行为一致
MK=$C/Makefile
if grep -qE '^[[:space:]]*-Zomit-(crate|impl)-disambiguators=y \\$' $MK; then
	sed -i -E '/^[[:space:]]*-Zomit-(crate|impl)-disambiguators=y \\$/d' $MK
	echo "rustc: Android's own -Zomit-*-disambiguators left out"
fi
if grep -q 'Zomit-.*disambiguators' $MK; then echo "rustc options: edit failed"; exit 1; fi

# 跳过 vendor 设备树中缺少传感器的温区，避免中断整个温区解析流程
TO=$C/drivers/thermal/thermal_of.c
if ! grep -q 'k618: a zone without a sensor' $TO; then
	perl -0pi -e 's|\t\tif \(count <= 0\) \{\n\t\t\tpr_err\("%pOFn: missing thermal sensor\\n", child\);\n\t\t\treturn ERR_PTR\(-EINVAL\);\n\t\t\}|\t\tif (count <= 0) {\n\t\t\t/* k618: a zone without a sensor is skipped, as older kernels did */\n\t\t\tpr_debug("%pOFn: missing thermal sensor\\n", child);\n\t\t\tcontinue;\n\t\t}|' $TO
	grep -q 'k618: a zone without a sensor' $TO || { echo "thermal_of: edit failed"; exit 1; }
	echo "thermal zones without a sensor skipped"
fi

# 关闭 netlink 扩展权限检查：原厂 ROM 的 sepolicy 基于不支持该特性的 6.6 编写
SE=$C/security/selinux/include/security.h
if ! grep -q 'k618: the old netlink checks' $SE; then
	perl -0pi -e 's|static inline bool selinux_policycap_netlink_xperm\(void\)\n\{\n\treturn READ_ONCE\(\n\t\tselinux_state.policycap\[POLICYDB_CAP_NETLINK_XPERM\]\);\n\}|static inline bool selinux_policycap_netlink_xperm(void)\n{\n\t/* k618: the old netlink checks, as 6.6 */\n\treturn false;\n}|' $SE
	grep -q 'k618: the old netlink checks' $SE || { echo "selinux: edit failed"; exit 1; }
	echo "netlink extended permissions off"
fi

# 恢复 Android 6.6 的 netlink 路由权限细分：android15-6.6 曾包含 RTM_GETLINK 与 RTM_GETNEIGH 补丁，
# 当 sepolicy 置位 Android netlink 标志（libsepol 设置的 config 第 31、30 位）时，RTM_GETLINK 检查
# nlmsg_readpriv、RTM_GETNEIGH/RTM_GETNEIGHTBL 检查 nlmsg_getneigh（普通应用无此权限）。6.18 改为
# 依赖 netlink_xperm（已在上方关闭），导致三者均退回 nlmsg_read，任意应用都能读取 Wi-Fi MAC 与局域网
# 邻居表（Duck Detector "permission boundary check"，原厂 6.6 返回 EACCES）
SD=$C/security/selinux
if ! grep -q 'k618: Android netlink route permissions' $SD/nlmsgtab.c; then
	python3 -I - "$SD" <<'PY2'
import sys
d = sys.argv[1]
def edit(rel, old, new):
	p = f"{d}/{rel}"; t = open(p).read()
	assert t.count(old) == 1, f"selinux android netlink: {rel}: anchor"
	open(p, "w").write(t.replace(old, new, 1))
edit("include/classmap.h",
     '\t{ "netlink_route_socket",\n\t  { COMMON_SOCK_PERMS, "nlmsg_read", "nlmsg_write", "nlmsg", NULL } },\n',
     '\t{ "netlink_route_socket",\n\t  { COMMON_SOCK_PERMS, "nlmsg_read", "nlmsg_write", "nlmsg",\n'
     '\t    "nlmsg_readpriv", "nlmsg_getneigh", NULL } },\t/* k618: Android\'s two */\n')
edit("ss/policydb.h", "#define POLICYDB_CONFIG_MLS 1\n",
     "#define POLICYDB_CONFIG_MLS 1\n"
     "#define POLICYDB_CONFIG_ANDROID_NETLINK_ROUTE (1U << 31)\t/* k618: Android's */\n"
     "#define POLICYDB_CONFIG_ANDROID_NETLINK_GETNEIGH (1U << 30)\n")
edit("ss/policydb.h", "\tunsigned int allow_unknown : 1;\n",
     "\tunsigned int allow_unknown : 1;\n"
     "\tunsigned int android_netlink_route : 1;\t/* k618: Android's netlink flags */\n"
     "\tunsigned int android_netlink_getneigh : 1;\n")
edit("ss/policydb.c", "\tp->allow_unknown = !!(le32_to_cpu(buf[1]) & ALLOW_UNKNOWN);\n",
     "\tp->allow_unknown = !!(le32_to_cpu(buf[1]) & ALLOW_UNKNOWN);\n"
     "\tp->android_netlink_route = !!(le32_to_cpu(buf[1]) & POLICYDB_CONFIG_ANDROID_NETLINK_ROUTE);\n"
     "\tp->android_netlink_getneigh = !!(le32_to_cpu(buf[1]) & POLICYDB_CONFIG_ANDROID_NETLINK_GETNEIGH);\n")
edit("ss/policydb.c", "\tif (p->allow_unknown)\n\t\tconfig |= ALLOW_UNKNOWN;\n",
     "\tif (p->allow_unknown)\n\t\tconfig |= ALLOW_UNKNOWN;\n"
     "\tif (p->android_netlink_route)\t/* k618: Android's netlink flags */\n"
     "\t\tconfig |= POLICYDB_CONFIG_ANDROID_NETLINK_ROUTE;\n"
     "\tif (p->android_netlink_getneigh)\n"
     "\t\tconfig |= POLICYDB_CONFIG_ANDROID_NETLINK_GETNEIGH;\n")
# 放在独立全局变量而非 struct selinux_state 内部，确保 sizeof(struct selinux_state) 与 Google GKI 112B 完全一致
edit("include/security.h", "extern struct selinux_state selinux_state;\n",
     "extern struct selinux_state selinux_state;\n"
     "extern bool selinux_android_netlink_route;\t/* k618: Android's netlink flags (outside selinux_state) */\n"
     "extern bool selinux_android_netlink_getneigh;\n")
edit("ss/services.c",
     '\t\t\tpr_info("SELinux:  unknown policy capability %u\\n",\n\t\t\t\ti);\n\t}\n}\n',
     '\t\t\tpr_info("SELinux:  unknown policy capability %u\\n",\n\t\t\t\ti);\n\t}\n\n'
     "\t/* k618: Android's netlink flags (nlmsgtab.c) */\n"
     "\tWRITE_ONCE(selinux_android_netlink_route, p->android_netlink_route);\n"
     "\tWRITE_ONCE(selinux_android_netlink_getneigh, p->android_netlink_getneigh);\n}\n\n"
     "bool selinux_android_netlink_route;\n"
     "bool selinux_android_netlink_getneigh;\n")
edit("nlmsgtab.c",
     "\t\treturn nlmsg_perm(nlmsg_type, perm, nlmsg_route_perms,\n\t\t\t\t  sizeof(nlmsg_route_perms));\n\t\tbreak;\n\tcase SECCLASS_NETLINK_TCPDIAG_SOCKET:\n",
     "\t\t{\t/* k618: Android netlink route permissions, as android15-6.6 */\n"
     "\t\t\tint err = nlmsg_perm(nlmsg_type, perm, nlmsg_route_perms,\n"
     "\t\t\t\t\t     sizeof(nlmsg_route_perms));\n"
     "\n"
     "\t\t\tif (!err && nlmsg_type == RTM_GETLINK &&\n"
     "\t\t\t    READ_ONCE(selinux_android_netlink_route))\n"
     "\t\t\t\t*perm = NETLINK_ROUTE_SOCKET__NLMSG_READPRIV;\n"
     "\t\t\telse if (!err && (nlmsg_type == RTM_GETNEIGH ||\n"
     "\t\t\t\t\t  nlmsg_type == RTM_GETNEIGHTBL) &&\n"
     "\t\t\t\t READ_ONCE(selinux_android_netlink_getneigh))\n"
     "\t\t\t\t*perm = NETLINK_ROUTE_SOCKET__NLMSG_GETNEIGH;\n"
     "\t\t\treturn err;\n"
     "\t\t}\n"
     "\tcase SECCLASS_NETLINK_TCPDIAG_SOCKET:\n")
PY2
	echo "selinux: Android's netlink route permissions (RTM_GETLINK nlmsg_readpriv, RTM_GETNEIGH nlmsg_getneigh)"
fi

# FUSE：禁止通过不可见字符绕过 Android/data 隔离。/data/media 启用了大小写折叠（casefolding），内核折叠
# 会丢弃 Unicode 默认可忽略码点（零宽空格/连接符、软连字符、变体选择符等），但 MediaProvider 的 FUSE
# 守护进程仅忽略字母大小写："Android<U+200B>/data/<package>" 会绕过守护进程的绑定挂载、FUSE-BPF 与
# 按应用过滤，却被下层文件系统解析到真实目录，导致任意应用可探测已安装包名（Duck Detector 的
# "Android/data ZWC Bypass" 与 "Ignorable CodePoint Bypass"，原厂 6.6 亦存在）。此处在 FUSE-BPF 与
# 守护进程之前拦截：凡仅由 ASCII 与可忽略码点组成（至少含一个可忽略码点）且去除后为 Android/data/obb/media
# 的路径名直接返回 ENOENT，其余名称（含 emoji）不受影响。相当于 5ec1cff/FuseFixer 守护进程方案的内核侧实现。
FD=$C/fs/fuse/dir.c
if ! grep -q 'k618: no Android/data through invisible characters' $FD; then
	python3 -I - "$FD" <<'PY2'
import sys
p = sys.argv[1]; t = open(p).read()
def edit(old, new):
	global t
	assert t.count(old) == 1, "fuse dir.c: anchor"
	t = t.replace(old, new, 1)
edit('#include <linux/kernel.h>\n', '#include <linux/kernel.h>\n#include <linux/ctype.h>\t/* k618 */\n')
helpers = r'''/* k618: no Android/data through invisible characters (tools/prep_common.sh) */
static bool fuse_k618_ignorable(u32 c)
{
	/* Unicode's Default_Ignorable_Code_Point, which casefolding drops */
	return c == 0x00ad || c == 0x034f || c == 0x061c ||
	       (c >= 0x115f && c <= 0x1160) || (c >= 0x17b4 && c <= 0x17b5) ||
	       (c >= 0x180b && c <= 0x180f) || (c >= 0x200b && c <= 0x200f) ||
	       (c >= 0x202a && c <= 0x202e) || (c >= 0x2060 && c <= 0x206f) ||
	       c == 0x3164 || (c >= 0xfe00 && c <= 0xfe0f) || c == 0xfeff ||
	       c == 0xffa0 || (c >= 0xfff0 && c <= 0xfff8) ||
	       (c >= 0x1bca0 && c <= 0x1bca3) || (c >= 0x1d173 && c <= 0x1d17a) ||
	       (c >= 0xe0000 && c <= 0xe0fff);
}

static bool fuse_k618_disguised_name(const struct qstr *name)
{
	static const char * const guarded[] = { "android", "data", "obb", "media" };
	char buf[8];
	unsigned int i = 0, n = 0, k, l;
	bool ignorable = false;
	u32 c;

	while (i < name->len) {
		u8 b = name->name[i];

		if (b < 0x80) {
			if (n == sizeof(buf))
				return false;
			buf[n++] = tolower(b);
			i++;
			continue;
		}
		if ((b & 0xe0) == 0xc0) {
			c = b & 0x1f;
			l = 2;
		} else if ((b & 0xf0) == 0xe0) {
			c = b & 0x0f;
			l = 3;
		} else if ((b & 0xf8) == 0xf0) {
			c = b & 0x07;
			l = 4;
		} else {
			return false;
		}
		if (i + l > name->len)
			return false;
		for (k = 1; k < l; k++) {
			if ((name->name[i + k] & 0xc0) != 0x80)
				return false;
			c = (c << 6) | (name->name[i + k] & 0x3f);
		}
		if (!fuse_k618_ignorable(c))
			return false;
		ignorable = true;
		i += l;
	}
	if (!ignorable)
		return false;
	for (k = 0; k < ARRAY_SIZE(guarded); k++)
		if (strlen(guarded[k]) == n && !memcmp(buf, guarded[k], n))
			return true;
	return false;
}

static struct dentry *fuse_lookup(struct inode *dir, struct dentry *entry,
				  unsigned int flags)
{
'''
edit('static struct dentry *fuse_lookup(struct inode *dir, struct dentry *entry,\n\t\t\t\t  unsigned int flags)\n{\n', helpers)
edit('#ifdef CONFIG_FUSE_BPF\n\tstruct fuse_err_ret fer;\n\n\tfer = fuse_bpf_backing(dir, struct fuse_lookup_io,\n\t\t\t       fuse_lookup_initialize, fuse_lookup_backing,\n',
     '#ifdef CONFIG_FUSE_BPF\n\tstruct fuse_err_ret fer;\n#endif\n\n'
     '\t/* k618: what reads Android, data, obb or media only without its invisible characters */\n'
     '\tif (fuse_k618_disguised_name(&entry->d_name))\n\t\treturn ERR_PTR(-ENOENT);\n\n'
     '#ifdef CONFIG_FUSE_BPF\n\tfer = fuse_bpf_backing(dir, struct fuse_lookup_io,\n\t\t\t       fuse_lookup_initialize, fuse_lookup_backing,\n')
open(p, "w").write(t)
PY2
	echo "fuse: no Android/data through invisible characters"
fi

# 内核 load_file/load_data 权限检查：6.6 时代 sepolicy（如 OPD2413 的 ColorOS 16.0.7）在 system 类中
# 仅定义了 module_load，未定义 firmware_load / kexec_* / policy_load / x509_certificate_load；在
# handle_unknown=deny 下每次 request_firmware() 都会触发 avc: denied { firmware_load }。
# 此处对齐 6.6 的 selinux_kernel_read_file()/selinux_kernel_load_data() 行为，仅校验 module_load。
SH=$C/security/selinux/hooks.c
if ! grep -q 'k618: 6.6-era sepolicy' $SH; then
	python3 -I - "$SH" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = ("static int selinux_kernel_load_from_file(struct file *file, u32 requested)\n"
       "{\n"
       "\tstruct common_audit_data ad;\n"
       "\tstruct inode_security_struct *isec;\n"
       "\tstruct file_security_struct *fsec;\n"
       "\tu32 sid = current_sid();\n"
       "\tint rc;\n\n"
       "\tif (file == NULL)\n")
new = ("static int selinux_kernel_load_from_file(struct file *file, u32 requested)\n"
       "{\n"
       "\tstruct common_audit_data ad;\n"
       "\tstruct inode_security_struct *isec;\n"
       "\tstruct file_security_struct *fsec;\n"
       "\tu32 sid = current_sid();\n"
       "\tint rc;\n\n"
       "\t/* k618: 6.6-era sepolicy only defines module_load in class system, not firmware_load etc. */\n"
       "\tif (requested != SYSTEM__MODULE_LOAD)\n"
       "\t\treturn 0;\n\n"
       "\tif (file == NULL)\n")
assert t.count(old) == 1, "selinux_kernel_load_from_file anchor"
open(p, "w").write(t.replace(old, new, 1))
PY
	grep -q 'k618: 6.6-era sepolicy' $SH || { echo "selinux firmware_load: edit failed"; exit 1; }
	echo "selinux: non-module kernel_load checks bypassed for 6.6-era sepolicy"
fi

# 面向 6.6 时代 vendor sepolicy（如 OPD2413 的 ColorOS 16）的 HMBird II SELinux 兼容规则：
# 原厂 vendor_sepolicy 缺少 BpfControl::getBpfStatus() 所需的 hal_gameopt_oplus_aidl -> bpfloader /
# oplus_hmbird_proc 规则，也缺少内置 6.18 oplusHmbirdBpfManager 自动拉起与 game_pid 自动挂载所需的
# kernel -> property_socket / opluscvt_socket / cpufreq 权限。
SS=$C/security/selinux/ss/services.c
if [ "$HMBIRD" = 1 ] && ! grep -q 'selinux_k618_patch_hmbird' $SS; then
	python3 -I - "$SS" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
anchor = """int security_load_policy(void *data, size_t len,
\t\t\t struct selinux_load_state *load_state)"""
helper = """static void selinux_k618_allow(struct policydb *p, const char *src,
\t\t\t       const char *tgt, const char *cls,
\t\t\t       const char *const *perms)
{
\tstruct type_datum *st, *tt;
\tstruct class_datum *cd;
\tstruct perm_datum *pd;
\tstruct avtab_key key;
\tstruct avtab_datum datum;
\tstruct avtab_node *node;
\tu32 mask = 0;
\tint i;

\tst = symtab_search(&p->p_types, src);
\ttt = symtab_search(&p->p_types, tgt);
\tcd = symtab_search(&p->p_classes, cls);
\tif (!st || !tt || !cd)
\t\treturn;

\tfor (i = 0; perms[i]; i++) {
\t\tpd = symtab_search(&cd->permissions, perms[i]);
\t\tif (!pd && cd->comdatum)
\t\t\tpd = symtab_search(&cd->comdatum->permissions, perms[i]);
\t\tif (pd && pd->value >= 1 && pd->value <= 32)
\t\t\tmask |= 1U << (pd->value - 1);
\t}
\tif (!mask)
\t\treturn;

\tmemset(&key, 0, sizeof(key));
\tkey.source_type = st->value;
\tkey.target_type = tt->value;
\tkey.target_class = cd->value;
\tkey.specified = AVTAB_ALLOWED;

\tnode = avtab_search_node(&p->te_avtab, &key);
\tif (node) {
\t\tnode->datum.u.data |= mask;
\t} else {
\t\tdatum.u.data = mask;
\t\tavtab_insert_nonunique(&p->te_avtab, &key, &datum);
\t}
}

static void selinux_k618_patch_hmbird(struct policydb *p)
{
\tstatic const char *const dir_r[] = { "search", "read", "open", "getattr", NULL };
\tstatic const char *const file_r[] = { "read", "open", "getattr", NULL };
\tstatic const char *const file_rw[] = { "read", "write", "open", "getattr", NULL };
\tstatic const char *const sock_w[] = { "write", NULL };
\tstatic const char *const sock_rw[] = { "read", "write", NULL };
\tstatic const char *const usock_cli[] = {
\t\t"connectto", "read", "write", "getattr", "getopt", "setopt", NULL
\t};
\tstatic const char *const usock_rw[] = {
\t\t"read", "write", "getattr", "getopt", "setopt", NULL
\t};
\tstatic const char *const prop_set[] = { "set", NULL };
\tstatic const char *const proc_sig[] = { "signal", NULL };

\tif (!symtab_search(&p->p_types, "oplus_hmbird_proc"))
\t\treturn;

\t/* ColorOS gameopt-service / oiface -> HMBird II */
\tselinux_k618_allow(p, "hal_gameopt_oplus_aidl", "bpfloader", "dir", dir_r);
\tselinux_k618_allow(p, "hal_gameopt_oplus_aidl", "bpfloader", "file", file_r);
\tselinux_k618_allow(p, "hal_gameopt_oplus_aidl", "oplus_hmbird_proc", "dir", dir_r);
\tselinux_k618_allow(p, "hal_gameopt_oplus_aidl", "oplus_hmbird_proc", "file", file_rw);
\tselinux_k618_allow(p, "oiface", "bpfloader", "unix_stream_socket", usock_cli);
\tselinux_k618_allow(p, "bpfloader", "oiface", "unix_stream_socket", usock_rw);
\tselinux_k618_allow(p, "bpfloader", "hal_gameopt_oplus_aidl", "process", proc_sig);

\t/* Kernel built-in HMBird II boot-start (ctl.start) and game_pid auto-attach */
\tselinux_k618_allow(p, "kernel", "property_socket", "sock_file", sock_w);
\tselinux_k618_allow(p, "kernel", "init", "unix_stream_socket", usock_cli);
\tselinux_k618_allow(p, "kernel", "ctl_start_prop", "property_service", prop_set);
\tselinux_k618_allow(p, "kernel", "opluscvt_socket", "sock_file", sock_rw);
\tselinux_k618_allow(p, "kernel", "opluscvt_socket", "unix_stream_socket", usock_cli);
\tselinux_k618_allow(p, "kernel", "bpfloader", "unix_stream_socket", usock_cli);
\tselinux_k618_allow(p, "bpfloader", "kernel", "unix_stream_socket", usock_rw);
\tselinux_k618_allow(p, "kernel", "proc", "file", file_r);
\tselinux_k618_allow(p, "kernel", "sysfs_devices_system_cpu", "file", file_rw);

\tpr_info("SELinux: k618 applied HMBird II compatibility rules\\n");
}

""" + anchor
call_old = """\trc = policydb_read(&newpolicy->policydb, fp);
\tif (rc)
\t\tgoto err_sidtab;"""
call_new = """\trc = policydb_read(&newpolicy->policydb, fp);
\tif (rc)
\t\tgoto err_sidtab;

\tselinux_k618_patch_hmbird(&newpolicy->policydb);"""
assert t.count(anchor) == 1, "security_load_policy anchor"
assert t.count(call_old) == 1, "policydb_read call anchor"
t = t.replace(anchor, helper, 1).replace(call_old, call_new, 1)
open(p, "w").write(t)
PY
	grep -q 'selinux_k618_patch_hmbird' $SS || { echo "selinux hmbird rules: edit failed"; exit 1; }
	echo "selinux: HMBird II policydb compatibility rules added"
elif [ "$HMBIRD" != 1 ] && grep -q 'selinux_k618_patch_hmbird' $SS; then
	echo "prep_common: OP13_HMBIRD=0 but $SS still contains HMBird SELinux rules; start from a clean src/common checkout" >&2
	exit 1
fi

# 面向 6.6 时代 ColorOS 16 sepolicy 的 memcg v2 SELinux 兼容规则（始终启用，独立于 OP13_HMBIRD）：
# 将所有 AVTAB_ALLOWED 的 cgroup -> cgroup_v2 目录/文件规则镜像过去，确保闭源 ColorOS 服务
# （nandswap、osense、athena、lmkd、system_server、init 等）对 /sys/fs/cgroup memory.* 节点保持
# 相同权限，并授予 kernel 及早期启动流程配置 /dev/.op13_memcg_v2 与 cgroup_v2 所需权限。
if ! grep -q 'selinux_k618_patch_memcg_v2' $SS; then
	python3 -I - "$SS" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
anchor = """int security_load_policy(void *data, size_t len,
\t\t\t struct selinux_load_state *load_state)"""
helper = """struct op13_avtab_mirror {
\tu16 source_type;
\tu16 target_class;
\tu32 data;
};

static void selinux_k618_memcg_v2_allow(struct policydb *p, const char *src,
\t\t\t\t\tconst char *tgt, const char *cls,
\t\t\t\t\tconst char *const *perms)
{
\tstruct type_datum *st, *tt;
\tstruct class_datum *cd;
\tstruct perm_datum *pd;
\tstruct avtab_key key;
\tstruct avtab_datum datum;
\tstruct avtab_node *node;
\tu32 mask = 0;
\tint i;

\tst = symtab_search(&p->p_types, src);
\ttt = symtab_search(&p->p_types, tgt);
\tcd = symtab_search(&p->p_classes, cls);
\tif (!st || !tt || !cd)
\t\treturn;

\tfor (i = 0; perms[i]; i++) {
\t\tpd = symtab_search(&cd->permissions, perms[i]);
\t\tif (!pd && cd->comdatum)
\t\t\tpd = symtab_search(&cd->comdatum->permissions, perms[i]);
\t\tif (pd && pd->value >= 1 && pd->value <= 32)
\t\t\tmask |= 1U << (pd->value - 1);
\t}
\tif (!mask)
\t\treturn;

\tmemset(&key, 0, sizeof(key));
\tkey.source_type = st->value;
\tkey.target_type = tt->value;
\tkey.target_class = cd->value;
\tkey.specified = AVTAB_ALLOWED;

\tnode = avtab_search_node(&p->te_avtab, &key);
\tif (node) {
\t\tnode->datum.u.data |= mask;
\t} else {
\t\tmemset(&datum, 0, sizeof(datum));
\t\tdatum.u.data = mask;
\t\tavtab_insert_nonunique(&p->te_avtab, &key, &datum);
\t}
}

static void selinux_k618_patch_memcg_v2(struct policydb *p)
{
\tstatic const char *const cg2_kdir[] = {
\t\t"search", "read", "write", "open", "getattr", "setattr",
\t\t"add_name", "remove_name", "create", "rmdir", NULL,
\t};
\tstatic const char *const cg2_kfile[] = {
\t\t"read", "write", "open", "getattr", "setattr", NULL,
\t};
\tstatic const char *const stage_kdir[] = {
\t\t"search", "read", "write", "open", "getattr", "setattr",
\t\t"add_name", "remove_name", "create", "rmdir", "relabelfrom", NULL,
\t};
\tstatic const char *const stage_kfile[] = {
\t\t"create", "read", "write", "open", "getattr", "setattr",
\t\t"unlink", "relabelfrom", NULL,
\t};
\tstatic const char *const vcfg_kdir[] = {
\t\t"search", "read", "open", "getattr", "setattr", "relabelto", NULL,
\t};
\tstatic const char *const vcfg_kfile[] = {
\t\t"read", "write", "open", "getattr", "setattr", "relabelto", NULL,
\t};
\tstatic const char *const vcfg_udir[] = {
\t\t"search", "read", "open", "getattr", NULL,
\t};
\tstatic const char *const vcfg_ufile[] = {
\t\t"read", "open", "getattr", "map", NULL,
\t};
\tstatic const char *const dev_udir[] = {
\t\t"search", "getattr", NULL,
\t};
\tstatic const char *const kcap[] = {
\t\t"dac_override", "dac_read_search", "chown", "fowner", "fsetid", NULL,
\t};
\tstatic const char *const sysfs_krw[] = {
\t\t"read", "write", "open", "getattr", NULL,
\t};
\tstatic const char *const sysfs_kdir[] = {
\t\t"search", "read", "open", "getattr", NULL,
\t};
\tstatic const char *const blk_klnk[] = {
\t\t"read", "getattr", NULL,
\t};
\tstatic const char *const blk_kdev[] = {
\t\t"read", "write", "open", "getattr", "ioctl", NULL,
\t};
\tstatic const char *const vcfg_readers[] = {
\t\t"init", "vendor_init", "lmkd", "system_server", "zygote", NULL,
\t};
\tstruct type_datum *cgroup_t, *cgroup_v2_t;
\tstruct class_datum *dir_c, *file_c;
\tstruct avtab_node *cur, *node;
\tstruct op13_avtab_mirror *rules;
\tsize_t nrules = 0, idx = 0, mirrored = 0, j;
\tu32 i;

\tcgroup_t = symtab_search(&p->p_types, "cgroup");
\tcgroup_v2_t = symtab_search(&p->p_types, "cgroup_v2");
\tdir_c = symtab_search(&p->p_classes, "dir");
\tfile_c = symtab_search(&p->p_classes, "file");

\tif (p->te_avtab.htable && cgroup_t && cgroup_v2_t && dir_c && file_c) {
\t\tfor (i = 0; i < p->te_avtab.nslot; i++) {
\t\t\tfor (cur = p->te_avtab.htable[i]; cur; cur = cur->next) {
\t\t\t\tif (cur->key.specified == AVTAB_ALLOWED &&
\t\t\t\t    cur->key.target_type == cgroup_t->value &&
\t\t\t\t    (cur->key.target_class == dir_c->value ||
\t\t\t\t     cur->key.target_class == file_c->value))
\t\t\t\t\tnrules++;
\t\t\t}
\t\t}

\t\tif (nrules) {
\t\t\trules = kvmalloc_array(nrules, sizeof(*rules), GFP_KERNEL);
\t\t\tif (rules) {
\t\t\t\tfor (i = 0; i < p->te_avtab.nslot; i++) {
\t\t\t\t\tfor (cur = p->te_avtab.htable[i]; cur; cur = cur->next) {
\t\t\t\t\t\tif (cur->key.specified == AVTAB_ALLOWED &&
\t\t\t\t\t\t    cur->key.target_type == cgroup_t->value &&
\t\t\t\t\t\t    (cur->key.target_class == dir_c->value ||
\t\t\t\t\t\t     cur->key.target_class == file_c->value) &&
\t\t\t\t\t\t    idx < nrules) {
\t\t\t\t\t\t\trules[idx].source_type = cur->key.source_type;
\t\t\t\t\t\t\trules[idx].target_class = cur->key.target_class;
\t\t\t\t\t\t\trules[idx].data = cur->datum.u.data;
\t\t\t\t\t\t\tidx++;
\t\t\t\t\t\t}
\t\t\t\t\t}
\t\t\t\t}

\t\t\t\tfor (j = 0; j < idx; j++) {
\t\t\t\t\tstruct avtab_key key;
\t\t\t\t\tstruct avtab_datum datum;

\t\t\t\t\tmemset(&key, 0, sizeof(key));
\t\t\t\t\tkey.source_type = rules[j].source_type;
\t\t\t\t\tkey.target_type = cgroup_v2_t->value;
\t\t\t\t\tkey.target_class = rules[j].target_class;
\t\t\t\t\tkey.specified = AVTAB_ALLOWED;

\t\t\t\t\tnode = avtab_search_node(&p->te_avtab, &key);
\t\t\t\t\tif (node) {
\t\t\t\t\t\tnode->datum.u.data |= rules[j].data;
\t\t\t\t\t} else {
\t\t\t\t\t\tmemset(&datum, 0, sizeof(datum));
\t\t\t\t\t\tdatum.u.data = rules[j].data;
\t\t\t\t\t\tavtab_insert_nonunique(&p->te_avtab, &key, &datum);
\t\t\t\t\t}
\t\t\t\t\tmirrored++;
\t\t\t\t}
\t\t\t\tkvfree(rules);
\t\t\t}
\t\t}
\t}

\tselinux_k618_memcg_v2_allow(p, "kernel", "kernel", "capability", kcap);
\tselinux_k618_memcg_v2_allow(p, "kernel", "cgroup_v2", "dir", cg2_kdir);
\tselinux_k618_memcg_v2_allow(p, "kernel", "cgroup_v2", "file", cg2_kfile);
\tselinux_k618_memcg_v2_allow(p, "kernel", "sysfs_zram", "dir", sysfs_kdir);
\tselinux_k618_memcg_v2_allow(p, "kernel", "sysfs_zram", "file", sysfs_krw);
\tselinux_k618_memcg_v2_allow(p, "kernel", "sysfs", "dir", sysfs_kdir);
\tselinux_k618_memcg_v2_allow(p, "kernel", "sysfs", "file", sysfs_krw);
\tselinux_k618_memcg_v2_allow(p, "kernel", "block_device", "dir", sysfs_kdir);
\tselinux_k618_memcg_v2_allow(p, "kernel", "block_device", "lnk_file", blk_klnk);
\tselinux_k618_memcg_v2_allow(p, "kernel", "swap_block_device", "lnk_file", blk_klnk);
\tselinux_k618_memcg_v2_allow(p, "kernel", "swap_block_device", "blk_file", blk_kdev);
\tselinux_k618_memcg_v2_allow(p, "kernel", "device", "dir", stage_kdir);
\tselinux_k618_memcg_v2_allow(p, "kernel", "device", "file", stage_kfile);
\tselinux_k618_memcg_v2_allow(p, "kernel", "tmpfs", "dir", stage_kdir);
\tselinux_k618_memcg_v2_allow(p, "kernel", "tmpfs", "file", stage_kfile);
\tselinux_k618_memcg_v2_allow(p, "kernel", "vendor_configs_file", "dir", vcfg_kdir);
\tselinux_k618_memcg_v2_allow(p, "kernel", "vendor_configs_file", "file", vcfg_kfile);

\tfor (i = 0; vcfg_readers[i]; i++) {
\t\tselinux_k618_memcg_v2_allow(p, vcfg_readers[i], "vendor_configs_file", "dir", vcfg_udir);
\t\tselinux_k618_memcg_v2_allow(p, vcfg_readers[i], "vendor_configs_file", "file", vcfg_ufile);
\t\tselinux_k618_memcg_v2_allow(p, vcfg_readers[i], "device", "dir", dev_udir);
\t}

\tpr_info("SELinux: k618 applied memcg v2 compatibility rules (mirrored %zu rules)\\n",
\t\tmirrored);
}

""" + anchor
call_old = """\trc = policydb_read(&newpolicy->policydb, fp);
\tif (rc)
\t\tgoto err_sidtab;"""
call_new = """\trc = policydb_read(&newpolicy->policydb, fp);
\tif (rc)
\t\tgoto err_sidtab;

\tselinux_k618_patch_memcg_v2(&newpolicy->policydb);"""
assert t.count(anchor) == 1, "security_load_policy anchor"
assert t.count(call_old) == 1, "policydb_read call anchor"
t = t.replace(anchor, helper, 1).replace(call_old, call_new, 1)
open(p, "w").write(t)
PY
	grep -q 'selinux_k618_patch_memcg_v2' $SS || { echo "selinux memcg v2 rules: edit failed"; exit 1; }
	echo "selinux: memcg v2 policydb compatibility rules added"
fi

# 支持在已带有 DMA API cookie 的域上注册 vendor SMMU fault handler。仅在 handler 与 cookie 共用
# union（IOMMU_COOKIE_FAULT_HANDLER）的内核上需要处理；android17-6.18-lts 已将其拆分为独立字段，
# report_iommu_fault() 会直接调用，无需改动
IO=$C/drivers/iommu/iommu.c
if ! grep -q 'IOMMU_COOKIE_FAULT_HANDLER' $IO; then
	echo "iommu: the fault handler has its own fields here: nothing to change"
elif ! grep -q 'k618: the handler of a domain' $IO; then
	perl -0pi -e 's#\tif \(WARN_ON\(!domain \|\| domain->cookie_type != IOMMU_COOKIE_NONE\)\)\n\t\treturn;\n\n\tdomain->cookie_type = IOMMU_COOKIE_FAULT_HANDLER;#\tif (WARN_ON(!domain))\n\t\treturn;\n\n\t/*\n\t * k618: the handler of a domain that already carries a cookie (the DMA API\x27s, for every\n\t * vendor driver that asks for its device\x27s domain) goes into the Android vendor data;\n\t * report_iommu_fault() looks there too\n\t */\n\tif (domain->cookie_type != IOMMU_COOKIE_NONE) {\n\t\tdomain->android_vendor_data1[0] = (u64)(uintptr_t)handler;\n\t\tdomain->android_vendor_data1[1] = (u64)(uintptr_t)token;\n\t\treturn;\n\t}\n\n\tdomain->cookie_type = IOMMU_COOKIE_FAULT_HANDLER;#' $IO
	perl -0pi -e 's#(static void iommu_domain_init\(struct iommu_domain \*domain, unsigned int type,\n\t\t\t      const struct iommu_ops \*ops\)\n\{\n)#$1\tandroid_init_vendor_data(domain, 1);\t/* k618: no stale fault handler in a new domain */\n#' $IO
	perl -0pi -e 's#\tif \(domain->cookie_type == IOMMU_COOKIE_FAULT_HANDLER &&\n\t    domain->handler\)\n\t\tret = domain->handler\(domain, dev, iova, flags,\n\t\t\t\t\t\tdomain->handler_token\);\n#\tif (domain->cookie_type == IOMMU_COOKIE_FAULT_HANDLER &&\n\t    domain->handler)\n\t\tret = domain->handler(domain, dev, iova, flags,\n\t\t\t\t\t\tdomain->handler_token);\n\telse if (domain->android_vendor_data1[0])\t/* k618, see iommu_set_fault_handler() */\n\t\tret = ((iommu_fault_handler_t)(uintptr_t)domain->android_vendor_data1[0])(\n\t\t\tdomain, dev, iova, flags,\n\t\t\t(void *)(uintptr_t)domain->android_vendor_data1[1]);\n#' $IO
	grep -q 'k618: the handler of a domain' $IO && grep -q 'k618, see iommu_set_fault_handler' $IO \
		&& grep -q 'k618: no stale fault handler' $IO || { echo "iommu: edit failed"; exit 1; }
	echo "vendor SMMU fault handler kept in the domain's vendor data"
fi

# 内核命令行开关 op13_modload_tolerate=1：模块加载失败时记录日志并返回成功。Android 一阶段 init
# 遇到首个 insmod 失败即会中止启动，且设备 bootconfig 启用了 androidboot.load_modules_parallel，
# 无法保证独立容错模块最先加载；内置到内核则从启动伊始即生效。
MM=$C/kernel/module/main.c
if ! grep -q 'op13_modload_tolerate' $MM; then
	perl -0pi -e 's#(SYSCALL_DEFINE3\(init_module, void __user \*, umod,\n)#/*\n * op13: op13_modload_tolerate=1 -- a failed load is reported and answered as loaded, so that a\n * bring-up boot gets past modules that do not load yet (tools/prep_common.sh)\n */\nstatic bool op13_modload_tolerate;\ncore_param(op13_modload_tolerate, op13_modload_tolerate, bool, 0644);\n\nstatic int op13_tolerate(int err, struct file *file)\n{\n\tif (err >= 0 \|\| err == -EEXIST \|\| !op13_modload_tolerate)\n\t\treturn err;\n\tif (err == -ENOEXEC)\t/* built for another kernel: the loader names it already */\n\t\treturn 0;\n\tif (file)\n\t\tpr_emerg("op13: %pD did not load (%d), answered as loaded\\n", file, err);\n\telse\n\t\tpr_emerg("op13: init_module did not load (%d), answered as loaded\\n", err);\n\treturn 0;\n}\n\n$1#' $MM
	perl -0pi -e 's#\treturn load_module\(&info, uargs, 0\);\n\}\n\nstruct idempotent \{#\treturn op13_tolerate(load_module(&info, uargs, 0), NULL);\n}\n\nstruct idempotent {#' $MM
	perl -0pi -e 's#\treturn idempotent_init_module\(fd_file\(f\), uargs, flags\);\n\}#\treturn op13_tolerate(idempotent_init_module(fd_file(f), uargs, flags), fd_file(f));\n}#' $MM
	[ "$(grep -c 'op13_tolerate(' $MM)" = 3 ] || { echo "module load tolerance: edit failed"; exit 1; }
	echo "module load tolerance (op13_modload_tolerate) added"
fi
# 对为其他内核构建的模块（例如 Android 二阶段反复尝试加载的 6.6 vendor_dlkm 模块）仅详细打印前 20 次，
# 之后改为计数：test-26 中 1700 行此类日志曾将启动前 2.7 秒挤出 256 KB ramoops 缓冲。本构建自己的模块均
# 经过 build_bootimg.sh 的 CRC 校验，不会触发此日志。
if ! grep -q 'op13_foreign_modules' $MM; then
	python3 -I - "$MM" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
old = '''	if (shdr->sh_size != sizeof(struct module)) {
		pr_err("module %s: .gnu.linkonce.this_module section size must match the kernel's built struct module size at run time\\n",
		       info->name ?: "(missing .modinfo section or name field)");
		return -ENOEXEC;
	}'''
new = '''	if (shdr->sh_size != sizeof(struct module)) {
		static atomic_t op13_foreign_modules;	/* op13: tools/prep_common.sh */
		int n = atomic_inc_return(&op13_foreign_modules);

		if (n <= 20 || !(n % 500))
			pr_err("module %s: .gnu.linkonce.this_module section size must match the kernel's built struct module size at run time (%d so far%s)\\n",
			       info->name ?: "(missing .modinfo section or name field)", n,
			       n == 20 ? ", next ones counted only" : "");
		return -ENOEXEC;
	}'''
assert s.count(old) == 1, "struct module size check"
open(p, "w").write(s.replace(old, new))
PY
	grep -q 'op13_foreign_modules' $MM || { echo "foreign module message: edit failed"; exit 1; }
	echo "foreign module message capped"
fi

# 将 fw_devlink 的 "Fixed dependency cycle(s) with ..."（在该设备树上会产生 779 行刷屏日志）
# 降级为 pr_debug，为 dmesg/pstore 保留有价值的启动日志。
DC=$C/drivers/base/core.c
if grep -q 'pr_info("%pfwf: Fixed dependency cycle(s) with %pfwf' $DC; then
	sed -i 's|pr_info("%pfwf: Fixed dependency cycle(s) with %pfwf|pr_debug("%pfwf: Fixed dependency cycle(s) with %pfwf|' $DC
	grep -q 'pr_debug("%pfwf: Fixed dependency cycle(s)' $DC || { echo "fw_devlink cycle note: edit failed"; exit 1; }
	echo "fw_devlink cycle note: debug"
fi

# 按 android16-6.12 样式补回 android_vh_thermal_pm_notify_suspend：允许 vendor 模块在休眠期间保持
# 温区运行（温区中断可唤醒设备）。Qualcomm 的 qti_thermal_vendor_hooks（原厂一阶段模块）依赖此 hook，
# 缺失时该模块会被 SoC 构建剔除，导致休眠时所有温区停摆。
TH=$C/include/trace/hooks/thermal.h
TC=$C/drivers/thermal/thermal_core.c
VH=$C/drivers/android/vendor_hooks.c
if ! grep -q 'android_vh_thermal_pm_notify_suspend' $TH; then
	python3 -I - "$TH" "$TC" "$VH" <<'PY'
import sys
th, tc, vh = sys.argv[1:4]
def edit(path, old, new, n=1):
	t = open(path).read()
	assert t.count(old) == n, (path, old, t.count(old))
	open(path, "w").write(t.replace(old, new))
edit(th, "#include <trace/hooks/vendor_hooks.h>\n",
     "#include <trace/hooks/vendor_hooks.h>\n\nstruct thermal_zone_device;\n")
edit(th, "#endif /* _TRACE_HOOK_THERMAL_H */",
     "/* op13: as android16-6.12 (tools/prep_common.sh) */\n"
     "DECLARE_HOOK(android_vh_thermal_pm_notify_suspend,\n"
     "\tTP_PROTO(struct thermal_zone_device *tz, int *irq_wakeable),\n"
     "\tTP_ARGS(tz, irq_wakeable));\n\n#endif /* _TRACE_HOOK_THERMAL_H */")
edit(vh, "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_enable_thermal_genl_check);\n",
     "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_enable_thermal_genl_check);\n"
     "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_thermal_pm_notify_suspend);\t/* op13 */\n")
t = open(tc).read()
if "#include <trace/hooks/thermal.h>" not in t:
	# ahead of CREATE_TRACE_POINTS: vendor_hooks.c defines the hook, this file only calls it
	edit(tc, "#define CREATE_TRACE_POINTS\n#include \"thermal_trace.h\"\n",
	     "#include <trace/hooks/thermal.h>\t/* op13 */\n#define CREATE_TRACE_POINTS\n#include \"thermal_trace.h\"\n")
edit(tc, "\tlist_for_each_entry(tz, &thermal_tz_list, node)\n\t\tthermal_zone_pm_prepare(tz);\n",
     "\tlist_for_each_entry(tz, &thermal_tz_list, node) {\n\t\tint irq_wakeable = 0;\n\n"
     "\t\ttrace_android_vh_thermal_pm_notify_suspend(tz, &irq_wakeable);\t/* op13 */\n"
     "\t\tif (irq_wakeable)\n\t\t\tcontinue;\n\t\tthermal_zone_pm_prepare(tz);\n\t}\n")
edit(tc, "\tlist_for_each_entry(tz, &thermal_tz_list, node)\n\t\tthermal_zone_pm_complete(tz);\n",
     "\tlist_for_each_entry(tz, &thermal_tz_list, node) {\n\t\tint irq_wakeable = 0;\n\n"
     "\t\ttrace_android_vh_thermal_pm_notify_suspend(tz, &irq_wakeable);\t/* op13 */\n"
     "\t\tif (irq_wakeable)\n\t\t\tcontinue;\n\t\tthermal_zone_pm_complete(tz);\n\t}\n")
PY
	grep -q 'android_vh_thermal_pm_notify_suspend' $TH && grep -q 'trace_android_vh_thermal_pm_notify_suspend' $TC \
		|| { echo "thermal pm_notify_suspend hook: edit failed"; exit 1; }
	echo "android_vh_thermal_pm_notify_suspend added"
fi

# remoteproc 自动启动找不到固件时自动重试：本移植在一阶段即加载 SoC remoteproc（ADSP、CDSP），
# 此时 /vendor/firmware_mnt 尚未挂载且 ueventd 未就绪，报 "Direct firmware load for adsp.mdt failed
# with error -2"，6.18 核心不会重试，导致 DSP 持续离线且 adsprpcd/cdsprpcd 循环崩溃（test-43、test-45）。
# 原厂内核在二阶段才加载它们。此处在处理器仍离线时以 rproc_boot() 退避重试（2 秒起倍增至 16 秒，约 4 分钟）。
RP=$C/drivers/remoteproc/remoteproc_core.c
if ! grep -q 'op13_rproc_retry' $RP; then
	python3 -I - "$RP" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = ("static void rproc_auto_boot_callback(const struct firmware *fw, void *context)\n{\n"
       "\tstruct rproc *rproc = context;\n\n\trproc_boot(rproc);\n\n\trelease_firmware(fw);\n}\n")
assert t.count(old) == 1, "remoteproc auto boot: anchor"
new = r'''/* op13: auto-boot again once the firmware is there (tools/prep_common.sh) */
struct op13_rproc_retry {
	struct delayed_work work;
	struct rproc *rproc;
	unsigned int delay;
	unsigned int waited;
};

static void op13_rproc_retry_fn(struct work_struct *work)
{
	struct op13_rproc_retry *r = container_of(to_delayed_work(work), struct op13_rproc_retry, work);
	struct rproc *rproc = r->rproc;

	if (rproc->state == RPROC_OFFLINE) {
		if (!rproc_boot(rproc)) {
			dev_info(&rproc->dev, "op13: %s booted after %u s\n", rproc->firmware, r->waited);
		} else if (r->waited < 240) {
			r->waited += r->delay;
			schedule_delayed_work(&r->work, r->delay * HZ);
			if (r->delay < 16)
				r->delay *= 2;
			return;
		} else {
			dev_warn(&rproc->dev, "op13: %s still not loadable after %u s\n", rproc->firmware, r->waited);
		}
	}
	put_device(&rproc->dev);
	kfree(r);
}

static void rproc_auto_boot_callback(const struct firmware *fw, void *context)
{
	struct rproc *rproc = context;

	if (!fw && rproc->state == RPROC_OFFLINE) {
		struct op13_rproc_retry *r = kzalloc(sizeof(*r), GFP_KERNEL);

		if (r) {
			dev_info(&rproc->dev, "op13: %s not there yet, auto-boot again later\n", rproc->firmware);
			r->rproc = rproc;
			r->delay = 2;
			r->waited = 2;
			get_device(&rproc->dev);
			INIT_DELAYED_WORK(&r->work, op13_rproc_retry_fn);
			schedule_delayed_work(&r->work, 2 * HZ);
			return;
		}
	}

	rproc_boot(rproc);

	release_firmware(fw);
}
'''
t = t.replace(old, new)
if "#include <linux/workqueue.h>" not in t:
	t = t.replace("#include <linux/slab.h>\n", "#include <linux/slab.h>\n#include <linux/workqueue.h>\n", 1)
open(p, "w").write(t)
PY
	grep -q 'op13_rproc_retry' $RP || { echo "remoteproc auto-boot retry: edit failed"; exit 1; }
	echo "remoteproc auto-boot retry added"
fi

# 按 android15-6.6 样式补回 android_rvh_commit_creds（include/trace/hooks/creds.h，ACK 6.18 已移除）：
# OnePlus 的 schedinfo（oplus_bsp_schedinfo，osi_amu.c）依赖它跟踪任务 uid 变更
CH=$C/include/trace/hooks/creds.h
if [ ! -f $CH ]; then
	cat > $CH <<'EOT'
/* SPDX-License-Identifier: GPL-2.0 */
/* op13: as android15-6.6 has it (tools/prep_common.sh) */
#undef TRACE_SYSTEM
#define TRACE_SYSTEM creds
#undef TRACE_INCLUDE_PATH
#define TRACE_INCLUDE_PATH trace/hooks
#if !defined(_TRACE_HOOK_CREDS_H) || defined(TRACE_HEADER_MULTI_READ)
#define _TRACE_HOOK_CREDS_H
#include <trace/hooks/vendor_hooks.h>

struct cred;
struct task_struct;
DECLARE_RESTRICTED_HOOK(android_rvh_commit_creds,
	TP_PROTO(const struct task_struct *task, const struct cred *new),
	TP_ARGS(task, new), 1);

#endif /* _TRACE_HOOK_CREDS_H */
/* This part must be outside protection */
#include <trace/define_trace.h>
EOT
	python3 -I - "$C/kernel/cred.c" "$C/drivers/android/vendor_hooks.c" <<'PY'
import sys
cr, vh = sys.argv[1:3]
def edit(path, old, new):
	t = open(path).read()
	assert t.count(old) == 1, (path, old)
	open(path, "w").write(t.replace(old, new, 1))
# 不在 kernel/cred.c 引入 <trace/hooks/creds.h>（否则会拉入额外完整类型定义并改变
# commit_creds/prepare_creds 等 6 个导出符号的 gendwarfksyms CRC）；改由 vendor_hooks.c
# 提供无头文件污染的转发函数 op13_trace_android_rvh_commit_creds()。
edit(cr, "#include <linux/uidgid.h>\n",
     "#include <linux/uidgid.h>\n"
     "extern void op13_trace_android_rvh_commit_creds(const struct task_struct *task, const struct cred *new);\t/* op13 */\n")
edit(cr, "\trcu_assign_pointer(task->cred, new);\n",
     "\trcu_assign_pointer(task->cred, new);\n\top13_trace_android_rvh_commit_creds(task, new);\t/* op13 */\n")
edit(vh, "#include <trace/hooks/user.h>\n", "#include <trace/hooks/user.h>\n#include <trace/hooks/creds.h>\t/* op13 */\n")
edit(vh, "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_free_user);\n",
     "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_free_user);\n"
     "EXPORT_TRACEPOINT_SYMBOL_GPL(android_rvh_commit_creds);\t/* op13 */\n"
     "void op13_trace_android_rvh_commit_creds(const struct task_struct *task, const struct cred *new);\n"
     "void op13_trace_android_rvh_commit_creds(const struct task_struct *task, const struct cred *new)\n"
     "{\n"
     "\ttrace_android_rvh_commit_creds(task, new);\n"
     "}\n")
PY
	grep -q 'op13_trace_android_rvh_commit_creds' $C/kernel/cred.c && grep -q 'android_rvh_commit_creds' $C/drivers/android/vendor_hooks.c \
		|| { echo "creds hook: edit failed"; exit 1; }
	echo "android_rvh_commit_creds added"
fi

# of_iommu_get_resv_regions()：当 "iommu-addresses" 条目无法转换（of_translate_dma_region() 返回
# NULL 且未写入 length）时终止该区域列表遍历，避免后续解引用 NULL。test-46（boot-full）中 Wi-Fi
# PCIe 设备（cnss2 -> msm_pcie_enumerate -> arm_smmu_get_resv_regions）在一阶段因此触发空指针 oops，
# 导致探测线程带锁崩溃、一阶段启动卡死。
OI=$C/drivers/iommu/of_iommu.c
if ! grep -q 'op13: an entry that does not translate' $OI; then
	python3 -I - "$OI" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = ("\t\t\t\tphys_addr_t iova;\n\t\t\t\tsize_t length;\n")
new = ("\t\t\t\tphys_addr_t iova;\n\t\t\t\tsize_t length = 0;\n")
assert t.count(old) == 1, "of_iommu length"
t = t.replace(old, new, 1)
old = ("\t\t\t\tmaps = of_translate_dma_region(np, maps, &iova, &length);\n"
       "\t\t\t\tif (length == 0) {\n")
new = ("\t\t\t\tmaps = of_translate_dma_region(np, maps, &iova, &length);\n"
       "\t\t\t\tif (!maps) {\t/* op13: an entry that does not translate ends the list */\n"
       "\t\t\t\t\tdev_warn(dev, \"cannot translate IOVA region in %pOF\\n\", it.node);\n"
       "\t\t\t\t\tbreak;\n\t\t\t\t}\n"
       "\t\t\t\tif (length == 0) {\n")
assert t.count(old) == 1, "of_iommu translate"
t = t.replace(old, new, 1)
open(p, "w").write(t)
PY
	grep -q 'op13: an entry that does not translate' $OI || { echo "of_iommu: edit failed"; exit 1; }
	echo "of_iommu_get_resv_regions: untranslatable entries end the list"
fi

# of_match_bus()：6.18 中缺少自身 "#address-cells" 的设备树节点不再匹配任何总线（6.6 的 "default"
# 总线会匹配并从父节点继承 cell 数），导致其下级地址全部无法转换。OnePlus 13 设备树中的 PCIe 根端口
# （pcie0_rp，仅有 reg 与 phandle）即属此类，致使 Wi-Fi 芯片（cnss_pci0）的 "iommu-addresses" 转换失败、
# 未设置保留 IOVA，cnss2 的 cnss_pci_get_iommu_addr() 在一阶段陷入死循环（test-55 卡开机 logo，CPU 6
# 停在 of_translate_dma_region）。此处恢复 6.6 行为：继承 3 个地址 cell 时用 default-flags，否则用 default。
OA=$C/drivers/of/address.c
if ! grep -q 'op13: a node without #address-cells' $OA; then
	python3 -I - "$OA" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = ("\tfor (i = 0; i < ARRAY_SIZE(of_busses); i++)\n"
       "\t\tif (!of_busses[i].match || of_busses[i].match(np))\n"
       "\t\t\treturn &of_busses[i];\n"
       "\treturn NULL;\n}\n")
new = ("\tfor (i = 0; i < ARRAY_SIZE(of_busses); i++)\n"
       "\t\tif (!of_busses[i].match || of_busses[i].match(np))\n"
       "\t\t\treturn &of_busses[i];\n"
       "\t/* op13: a node without #address-cells inherits its parents' cells, as in 6.6\n"
       "\t * (tools/prep_common.sh): default-flags for 3, default otherwise */\n"
       "\tif (np && !of_property_present(np, \"#address-cells\"))\n"
       "\t\treturn &of_busses[ARRAY_SIZE(of_busses) - (of_bus_n_addr_cells(np) == 3 ? 2 : 1)];\n"
       "\treturn NULL;\n}\n")
assert t.count(old) == 1, "of_match_bus"
t = t.replace(old, new, 1)
assert t.count('.name = "default-flags"') == 1 and t.index('.name = "default-flags"') < t.index('.name = "default",')
open(p, "w").write(t)
PY
	grep -q 'op13: a node without #address-cells' $OA || { echo "of_match_bus: edit failed"; exit 1; }
	echo "of_match_bus: nodes without #address-cells inherit their parents' cells again"
fi

# 节点缺少 #address-cells / #size-cells 而从父节点继承时，6.18 会各自触发一次 WARN（"Missing
# '#address-cells' in /firmware"、"Missing '#size-cells' in /soc/pcie@1c00000/pcie0_rp"，见 test-70）
# 并提示将对应平台加入排除列表。原厂设备树位于 vendor_boot 不可更改，且上方 of_match_bus 正依赖该继承：
# 将 SM8750（"qcom,sun"）加入排除列表，实际使用的 cell 数量不变。
OB=$C/drivers/of/base.c
if ! grep -q 'op13: the stock SM8750 DT' $OB; then
	python3 -I - "$OB" <<'PY2'
import re, sys
p = sys.argv[1]
t = open(p).read()
# the list's last condition (6.18.32: of_find_compatible_node(... "coreboot"); the LTS:
# of_coreboot_present()) gets the SM8750 after it
rx = re.compile(r"(#define EXCLUDED_DEFAULT_CELLS_PLATFORMS \( \\\n(?:\t[^\n]*\\\n)*?)(\t[^\n]*?) \\\n\)\n")
new = (r"\1\2 || \\\n\t/* op13: the stock SM8750 DT (tools/prep_common.sh) */ \\\n"
       r'\tof_machine_is_compatible("qcom,sun") \\\n)\n')
t, n = rx.subn(new, t, count=1)
assert n == 1, "EXCLUDED_DEFAULT_CELLS_PLATFORMS"
open(p, "w").write(t)
PY2
	grep -q 'op13: the stock SM8750 DT' $OB || { echo "of cells: edit failed"; exit 1; }
	echo "of cells: the SM8750 on the excluded list"
fi

# /proc/oplus_mem 与 /proc/task_info 被十余个 OnePlus 模块共享：各模块分别调用 proc_mkdir(name, NULL)，
# 后续调用会触发 "proc_dir_entry '/proc/oplus_mem' already registered" WARN 并打印调用栈（test-70 开机出现 6 次），
# 再回退使用 "oplus_mem/<entry>" 路径（6.6 同样存在该告警）。此处新增 op13_proc_mkdir_shared(name) 返回已存在
# 或新建的顶层目录，由 scripts/oplus_fix.py 将相关模块改调此函数，最终 proc 节点位置保持不变。
PG=$C/fs/proc/generic.c
PH=$C/include/linux/proc_fs.h
if ! grep -q 'op13_proc_mkdir_shared' $PG; then
	python3 -I - "$PG" "$PH" <<'PY2'
import sys
pg, ph = sys.argv[1], sys.argv[2]
t = open(pg).read()
old = "EXPORT_SYMBOL(proc_mkdir);\n"
new = (old + "\n/* op13: a top-level directory several modules share, the one there already or a new one\n"
       " * (tools/prep_common.sh) */\n"
       "struct proc_dir_entry *op13_proc_mkdir_shared(const char *name)\n{\n"
       "\tstruct proc_dir_entry *de;\n\n"
       "\tread_lock(&proc_subdir_lock);\n"
       "\tde = pde_subdir_find(&proc_root, name, strlen(name));\n"
       "\tread_unlock(&proc_subdir_lock);\n"
       "\tif (de && S_ISDIR(de->mode))\n\t\treturn de;\n"
       "\treturn proc_mkdir(name, NULL);\n}\n"
       "EXPORT_SYMBOL_GPL(op13_proc_mkdir_shared);\n")
assert t.count(old) == 1, "proc_mkdir export"
open(pg, "w").write(t.replace(old, new, 1))
t = open(ph).read()
old1 = "extern struct proc_dir_entry *proc_mkdir(const char *, struct proc_dir_entry *);\n"
new1 = old1 + "extern struct proc_dir_entry *op13_proc_mkdir_shared(const char *);\t/* op13 */\n"
old2 = ("static inline struct proc_dir_entry *proc_mkdir(const char *name,\n"
        "\tstruct proc_dir_entry *parent) {return NULL;}\n")
new2 = old2 + "static inline struct proc_dir_entry *op13_proc_mkdir_shared(const char *name) { return NULL; }\n"
assert t.count(old1) == 1 and t.count(old2) == 1, "proc_fs.h"
open(ph, "w").write(t.replace(old1, new1, 1).replace(old2, new2, 1))
PY2
	grep -q 'op13_proc_mkdir_shared' $PG || { echo "op13_proc_mkdir_shared: edit failed"; exit 1; }
	echo "op13_proc_mkdir_shared: shared top-level /proc directories"
fi

# 按 6.6 语义在首个无 procname 的哨兵项处截断 sysctl 表：6.6 时代 vendor 代码习惯以 { } 哨兵结尾，
# 虽然 register_sysctl() 自 6.6 起已按 ARRAY_SIZE 展开为 register_sysctl_sz()，但 6.11 从
# list_for_each_table_entry 移除了 "&& entry->procname" 终止条件，导致哨兵项被当作有效项并被
# sysctl_check_table() 整表拒绝（"procname is null"、"No proc_handler"）。test-71 中 fbg、
# game_frame_sync、sched-penalty 的 walt/sched_auto_penalty 及 6 个 net/oplus_* 共 9 张表全部创建失败，
# oplus_network_game_first 甚至因缺表返回 -ENOMEM 无法加载。register_net_sysctl_sz() 同样经此路径。
PS=$C/fs/proc/proc_sysctl.c
if ! grep -q 'op13: a table ends at its first' $PS; then
	python3 -I - "$PS" <<'PY2'
import sys
p = sys.argv[1]
t = open(p).read()
old = ("\tstruct ctl_dir *dir;\n\tstruct ctl_node *node;\n\n"
       "\theader = kzalloc(sizeof(struct ctl_table_header) +\n")
new = ("\tstruct ctl_dir *dir;\n\tstruct ctl_node *node;\n\n"
       "\t/* op13: a table ends at its first entry without a procname, its { } sentinel, as 6.6\n"
       "\t * read it (tools/prep_common.sh) */\n"
       "\tfor (size_t i = 0; i < table_size; i++) {\n"
       "\t\tif (!table[i].procname) {\n\t\t\ttable_size = i;\n\t\t\tbreak;\n\t\t}\n\t}\n\n"
       "\theader = kzalloc(sizeof(struct ctl_table_header) +\n")
assert t.count(old) == 1, "__register_sysctl_table"
open(p, "w").write(t.replace(old, new, 1))
PY2
	grep -q 'op13: a table ends at its first' $PS || { echo "sysctl sentinel: edit failed"; exit 1; }
	echo "sysctl: tables end at their { } sentinel, as in 6.6"
fi

# 导出 shmem_file()：6.18 LTS 将其从 shmem_fs.h 内联函数改为 mm/shmem.c 中的普通函数，而 arm64
# <asm/mman.h> 的内联函数 arch_calc_vm_flag_bits()（MTE 检查，所有包含 <linux/mman.h> 的模块都可能
# 触发）会调用它。未导出时相关模块无法链接（test-72 中 qcom-hv-haptics 报 "shmem_file" 未定义）。
# 仍采用内联实现的内核无需导出。
SM=$C/mm/shmem.c
if grep -q '^bool shmem_file(struct file \*file)$' $SM && ! grep -q 'EXPORT_SYMBOL_GPL(shmem_file);' $SM; then
	python3 -I - "$SM" <<'PY2'
import sys
p = sys.argv[1]
t = open(p).read()
old = ("\treturn file && file_inode(file)->i_fop == &shmem_file_operations;\n}\n")
new = old + "EXPORT_SYMBOL_GPL(shmem_file);\t/* op13: tools/prep_common.sh */\n"
assert t.count(old) == 1, "shmem_file"
open(p, "w").write(t.replace(old, new, 1))
PY2
	grep -q 'EXPORT_SYMBOL_GPL(shmem_file);' $SM || { echo "shmem_file export: edit failed"; exit 1; }
	echo "shmem_file: exported"
fi

# 将 interconnect 测试客户端的 src_node/dst_node debugfs 节点改为只读：6.18 LTS 让 debugfs_create_str()
# 拒绝可写权限并触发 WARN，而该客户端申请 0600 导致每次开机打印两次调用栈（test-72）且节点未创建。
# 改为只读 0400 即可正常创建。
IC=$C/drivers/interconnect/debugfs-client.c
if grep -q 'does not support writable files' $C/fs/debugfs/file.c && grep -q 'debugfs_create_str("src_node", 0600' $IC; then
	sed -i -e 's/debugfs_create_str("src_node", 0600,/debugfs_create_str("src_node", 0400,/' \
		-e 's/debugfs_create_str("dst_node", 0600,/debugfs_create_str("dst_node", 0400,/' $IC
	! grep -q 'debugfs_create_str("[sd][rs][ct]_node", 0600' $IC || { echo "icc debugfs: edit failed"; exit 1; }
	echo "interconnect debugfs client: its node names read-only"
fi

# 对从未注册过的 NAPI 上下文（napi->dev 为 NULL）执行删除或禁用时按 6.6 行为直接返回：6.18 会先调用
# netdev_lock(napi->dev) 导致空指针解引用。IPA 在拆除每个生产者管道时都会删除 TX NAPI（无论是否已注册），
# `adb reboot` 关机时（ipa3_wwan_remove -> ipa_teardown_sys_pipe -> netif_napi_del）曾在 dev->lock
# 偏移 0xa70 处 oops 并死机（log21）。
ND=$C/include/linux/netdevice.h
DV=$C/net/core/dev.c
if ! grep -q 'op13: a NAPI never added' $ND; then
	python3 -I - "$ND" "$DV" <<'PY'
import sys
nd, dv = sys.argv[1], sys.argv[2]
t = open(nd).read()
old = ("static inline void __netif_napi_del(struct napi_struct *napi)\n{\n"
       "\tnetdev_lock(napi->dev);\n")
new = ("static inline void __netif_napi_del(struct napi_struct *napi)\n{\n"
       "\tif (unlikely(!napi->dev))\t/* op13: a NAPI never added, as in 6.6 (tools/prep_common.sh) */\n"
       "\t\treturn;\n"
       "\tnetdev_lock(napi->dev);\n")
assert t.count(old) == 1, "__netif_napi_del"
open(nd, "w").write(t.replace(old, new, 1))
t = open(dv).read()
old = ("void napi_disable(struct napi_struct *n)\n{\n"
       "\tnetdev_lock(n->dev);\n")
new = ("void napi_disable(struct napi_struct *n)\n{\n"
       "\tif (unlikely(!n->dev))\t/* op13: a NAPI never added, as in 6.6 (tools/prep_common.sh) */\n"
       "\t\treturn;\n"
       "\tnetdev_lock(n->dev);\n")
assert t.count(old) == 1, "napi_disable"
open(dv, "w").write(t.replace(old, new, 1))
PY
	grep -q 'op13: a NAPI never added' $ND && grep -q 'op13: a NAPI never added' $DV \
		|| { echo "napi never added: edit failed"; exit 1; }
	echo "napi: a NAPI never added is deleted/disabled as in 6.6"
fi

# 将请求的 "walt" governor 兜底映射到 schedutil：原厂 vendor_boot 命令行以 cpufreq.default_governor=performance
# 启动，随后由 vendor post-boot 脚本切换为 "walt"。若未加载 WALT 模块则写入失败，导致全核长期锁定最高频、
# 机身空载发热（test-58）。兜底到 schedutil 可保证无 WALT 时仍能正常动态调频。
CF=$C/drivers/cpufreq/cpufreq.c
if ! grep -q 'op13: "walt" is schedutil' $CF; then
	python3 -I - "$CF" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = ("\tif (request_module(\"cpufreq_%s\", str_governor))\n\t\treturn NULL;\n\n"
       "\treturn get_governor(str_governor);\n}\n")
new = ("\tif (!request_module(\"cpufreq_%s\", str_governor)) {\n"
       "\t\tt = get_governor(str_governor);\n\t\tif (t)\n\t\t\treturn t;\n\t}\n\n"
       "\t/* op13: \"walt\" is schedutil -- WALT is not built, and the vendor's post-boot\n"
       "\t * script asks for it to leave the boot-time \"performance\" (tools/prep_common.sh) */\n"
       "\tif (!strcasecmp(str_governor, \"walt\")) {\n"
       "\t\tpr_info_once(\"cpufreq: governor walt requested, using schedutil\\n\");\n"
       "\t\treturn get_governor(\"schedutil\");\n\t}\n"
       "\treturn NULL;\n}\n")
assert t.count(old) == 1, "cpufreq_parse_governor"
open(p, "w").write(t.replace(old, new, 1))
PY
	grep -q 'op13: "walt" is schedutil' $CF || { echo "cpufreq walt: edit failed"; exit 1; }
	echo "cpufreq: governor walt -> schedutil"
fi

# 将命令行上限扩大至 4096 字节：bootloader 会在 boot 镜像命令行之后追加自身参数（msm_drm.dsi_display0=<面板>、
# oplus_bsp_tp_custom.dsi_display0=<面板> 等），配合本内核较长命令行时在 2048 字节处被截断
# （test-46 仅保留 2045 字节，丢失 oplus_bsp_tp_custom.dsi_display0 导致触控驱动报 "commandline not match" 无法探测）
CL=$C/arch/arm64/include/uapi/asm/setup.h
if ! grep -q 'COMMAND_LINE_SIZE	4096' $CL; then
	sed -i 's/^#define COMMAND_LINE_SIZE\t2048$/#define COMMAND_LINE_SIZE\t4096\t\/* op13: the bootloader appends after a long one *\//' $CL
	grep -q 'COMMAND_LINE_SIZE	4096' $CL || { echo "command line size: edit failed"; exit 1; }
	echo "command line size 4096"
fi

# 移除内置 KernelSU：保持内核 Image 纯净；KernelSU LKM（kernelsu.ko）由 scripts/build_ksu_lkm.sh
# 按本内核精确的 Module.symvers 与 vermagic 树外构建。
rm -f "$C/drivers/kernelsu"
sed -i '/obj-\$(CONFIG_KSU) += kernelsu\//d' "$C/drivers/Makefile"
sed -i '/source "drivers\/kernelsu\/Kconfig"/d' "$C/drivers/Kconfig"

# f2fs：导出 OnePlus 13 io_metrics（oplus_bsp_storage_io_metrics）所挂接的 tracepoint——
# ACK 6.18 默认未导出，此前导致 modpost 失败而回退到不含 f2fs 指标的 OnePlus 15 副本（walunt236/op13_kernel_6.18, f522388）
FS=$C/fs/f2fs/super.c
if ! grep -q 'op13: io_metrics' $FS; then
	python3 -I - "$FS" <<'PY2'
import sys
p = sys.argv[1]; t = open(p).read()
a = "#undef CREATE_TRACE_POINTS\n"
assert t.count(a) == 1, "f2fs super.c: anchor"
open(p, "w").write(t.replace(a, a + "/* op13: io_metrics probes these from a module (tools/prep_common.sh) */\n" + "".join(
    f"EXPORT_TRACEPOINT_SYMBOL_GPL({n});\n" for n in ("f2fs_issue_discard", "f2fs_gc_begin", "f2fs_gc_end",
    "f2fs_write_checkpoint", "f2fs_sync_file_enter", "f2fs_sync_file_exit"))))
PY2
	echo "f2fs: io_metrics' tracepoints exported"
fi

# binder 默认对除 -EINTR 外的所有失败 ioctl 打印 "ioctl %x %lx returned %d"；非阻塞 BINDER_WRITE_READ
# 用 -EAGAIN 表示当前无待处理工作（42 分钟内刷屏 4928 行 c0306201 返回 -11），此处一并静默，其余错误照常记录
# （walunt236/op13_kernel_6.18, e408d28）
BD=$C/drivers/android/binder.c
if ! grep -q 'op13: -EAGAIN is no error' $BD; then
	python3 -I - "$BD" <<'PY2'
import sys
p = sys.argv[1]; t = open(p).read()
a = "\tif (ret && ret != -EINTR)\n\t\tpr_info(\"%d:%d ioctl %x %lx returned %d\\n\", proc->pid, current->pid, cmd, arg, ret);\n"
assert t.count(a) == 1, "binder.c: anchor"
open(p, "w").write(t.replace(a, a.replace("ret != -EINTR)", "ret != -EINTR && ret != -EAGAIN)\t/* op13: -EAGAIN is no error (tools/prep_common.sh) */"), 1))
PY2
	echo "binder: -EAGAIN not logged as a failed ioctl"
fi

# 内置 NoMount（src/nomount，由 scripts/fetch.sh 固定版本）至 fs/nomount，按其 kernel/setup.sh 方式
# 接入（软链接、Makefile 条目及文件系统菜单中的 Kconfig，配置开关见 tools/config_gki.sh）。
# 使用软链接以保留 NoMount 自身的 git 树，供其 Makefile 读取版本号
NM_SRC=$ROOT/src/nomount/kernel/src
[ -f "$NM_SRC/Kconfig" ] || { echo "NoMount: $NM_SRC missing (scripts/fetch.sh)"; exit 1; }
ln -sfn ../../nomount/kernel/src "$C/fs/nomount"
[ -f "$C/fs/nomount/Kconfig" ] || { echo "NoMount: fs/nomount link broken"; exit 1; }
grep -q 'nomount/' "$C/fs/Makefile" || printf '\nobj-$(CONFIG_NOMOUNT) += nomount/\n' >> "$C/fs/Makefile"
if ! grep -q 'source "fs/nomount/Kconfig"' "$C/fs/Kconfig"; then
	# 插入到文件系统菜单最后一个 endmenu 之前
	n=$(grep -n '^endmenu' "$C/fs/Kconfig" | tail -1 | cut -d: -f1)
	sed -i "${n}i source \"fs/nomount/Kconfig\"" "$C/fs/Kconfig"
fi
[ "$(grep -c 'source "fs/nomount/Kconfig"' "$C/fs/Kconfig")" = 1 ] || { echo "NoMount: Kconfig edit failed"; exit 1; }
echo "NoMount: $(git -C "$ROOT/src/nomount" describe --tags) as fs/nomount"

# 内置 fgetpriority（src/fgetpriority，由 scripts/fetch.sh 固定版本；参照 Shaosu 集成方案
# JlANBA/op13_kernel_6.18 1e72ba2）至 drivers/fgetpriority（开关见 tools/config_gki.sh）。
# 拦截应用通过 getpriority/setpriority/ioprio_*（PRIO_USER / IOPRIO_WHO_USER）查询其他用户进程，
# 防止探测已安装和正在运行的其他应用（含 root 管理器）。开机时重定向这四个系统调用中的 find_user()，失败则回退 kprobes
FGP_SRC=$ROOT/src/fgetpriority/kernel
[ -f "$FGP_SRC/Kconfig" ] || { echo "fgetpriority: $FGP_SRC missing (scripts/fetch.sh)"; exit 1; }
ln -sfn ../../fgetpriority/kernel "$C/drivers/fgetpriority"
[ -f "$C/drivers/fgetpriority/Kconfig" ] || { echo "fgetpriority: drivers/fgetpriority link broken"; exit 1; }
grep -q 'fgetpriority/' "$C/drivers/Makefile" || printf '\nobj-$(CONFIG_FGETPRIORITY) += fgetpriority/\n' >> "$C/drivers/Makefile"
if ! grep -q 'source "drivers/fgetpriority/Kconfig"' "$C/drivers/Kconfig"; then
	n=$(grep -n '^endmenu' "$C/drivers/Kconfig" | tail -1 | cut -d: -f1)
	sed -i "${n}i source \"drivers/fgetpriority/Kconfig\"" "$C/drivers/Kconfig"
fi
[ "$(grep -c 'source "drivers/fgetpriority/Kconfig"' "$C/drivers/Kconfig")" = 1 ] || { echo "fgetpriority: Kconfig edit failed"; exit 1; }
echo "fgetpriority: $(git -C "$ROOT/src/fgetpriority" rev-parse --short HEAD) as drivers/fgetpriority"

# HMBird II 的 GKI 补丁（src/hmbird，由 scripts/fetch.sh 固定版本，Shaosu 维护）：
# 让 BPF 验证器将 struct rq 的 donor/curr/idle 视作 RCU 保护的任务指针，并在迭代器循环 8 轮后放宽精确标量，
# 使 OnePlus HMBird 遍历 CPU 运行队列的 BPF 程序通过 6.18 验证器；同时修正 fair.c 中 6.6 风格 vendor pick 与
# newidle hook（OnePlus sched_assist），避免将 sched_ext 任务误交给 CFS 或在有 sched_ext 任务排队时死循环。
# 两项改动仅在加载 sched_ext 调度器后生效，且仅当 OP13_HMBIRD=1 时应用一次（反向检查通过即跳过）。
if [ "$HMBIRD" = 1 ]; then
	for p in "$ROOT"/src/hmbird/patches/hmbird-ii/*.patch "$ROOT/tools/patches/hmbird-watchdog.patch"; do
		[ -f "$p" ] || { echo "HMBird: no patches in src/hmbird (scripts/fetch.sh)"; exit 1; }
		git -C "$C" apply --reverse --check "$p" 2> /dev/null && continue
		git -C "$C" apply --check "$p" || { echo "HMBird: $(basename "$p") does not apply"; exit 1; }
		git -C "$C" apply "$p"
		echo "HMBird: $(basename "$p")"
	done
else
	if grep -q 'BTF_TYPE_SAFE_RCU(struct rq)' "$C/kernel/bpf/verifier.c" \
			|| grep -q 'this_rq->scx.nr_running' "$C/kernel/sched/fair.c" \
			|| grep -q '"hmbird_II"' "$C/kernel/sched/ext.c"; then
		echo "prep_common: OP13_HMBIRD=0 but src/common still has HMBird patches applied; start from a clean src/common checkout" >&2
		exit 1
	fi
fi

# 为树内模块也生成精简基线 BTF（.BTF.base），而非仅限 KBUILD_EXTMOD：build_bootimg.sh 将 initramfs 层
# 与 cmdline 重链接进 vmlinux 时可能改变 vmlinux 的 BTF 类型数。缺少 .BTF.base 时，clk_scmi.ko 等树内模块
# 会残留过期的分离 BTF ID，导致用户态 libbpf（oplusHmbirdBpfManager）扫描模块 BTF 时报 -EINVAL 提前中止，
# 无法找到 oplus_bsp_sched_ext 的 kfunc。resolve_btfids 已按 obj->base_btf 自动门控 --distill_base。
BTF_MK=$C/scripts/Makefile.btf
if ! grep -q 'op13: distill_base for all modules' "$BTF_MK"; then
	python3 -I - "$BTF_MK" <<'PY2'
import sys
p = sys.argv[1]; t = open(p).read()
old = "resolve-btfids-flags-$(if $(KBUILD_EXTMOD),y) += --distill_base\n"
new = "# op13: distill_base for all modules (tools/prep_common.sh)\nresolve-btfids-flags-$(CONFIG_DEBUG_INFO_BTF_MODULES) += --distill_base\n"
assert t.count(old) == 1, "Makefile.btf: distill_base anchor"
open(p, "w").write(t.replace(old, new, 1))
PY2
	echo "BTF: --distill_base enabled for all modules"
fi

# 为 ColorOS 16 的 HMBird II 预编译 BPF 对象（libhmbird_v1/v2.so）提供 6.12 sched_ext kfunc 兼容别名：
# Linux 6.13 将 scx_bpf_dispatch() 重命名为 scx_bpf_dsq_insert()、scx_bpf_consume() 重命名为
# scx_bpf_dsq_move_to_local()，签名与语义完全一致。在相同 BTF kfunc 集合中保留薄封装别名，使 6.12-ABI
# 的 HMBird BPF 骨架可直接加载于 6.18。
SCX_EXT=$C/kernel/sched/ext.c
if [ "$HMBIRD" = 1 ] && ! grep -q 'op13: 6.12 sched_ext kfunc aliases' "$SCX_EXT"; then
	python3 -I - "$SCX_EXT" <<'PY2'
import sys
p = sys.argv[1]; t = open(p).read()
def edit(old, new, label):
	global t
	assert t.count(old) == 1, f"ext.c: {label} anchor"
	t = t.replace(old, new, 1)

edit(
"""__bpf_kfunc_end_defs();

BTF_KFUNCS_START(scx_kfunc_ids_enqueue_dispatch)
BTF_ID_FLAGS(func, scx_bpf_dsq_insert, KF_RCU)
BTF_ID_FLAGS(func, scx_bpf_dsq_insert_vtime, KF_RCU)
BTF_KFUNCS_END(scx_kfunc_ids_enqueue_dispatch)""",
"""/* op13: 6.12 sched_ext kfunc aliases (tools/prep_common.sh) */
__bpf_kfunc void scx_bpf_dispatch(struct task_struct *p, u64 dsq_id, u64 slice,
				  u64 enq_flags)
{
	scx_bpf_dsq_insert(p, dsq_id, slice, enq_flags);
}

__bpf_kfunc_end_defs();

BTF_KFUNCS_START(scx_kfunc_ids_enqueue_dispatch)
BTF_ID_FLAGS(func, scx_bpf_dsq_insert, KF_RCU)
BTF_ID_FLAGS(func, scx_bpf_dsq_insert_vtime, KF_RCU)
BTF_ID_FLAGS(func, scx_bpf_dispatch, KF_RCU)
BTF_KFUNCS_END(scx_kfunc_ids_enqueue_dispatch)""",
"scx_bpf_dispatch",
)

edit(
"""__bpf_kfunc_end_defs();

BTF_KFUNCS_START(scx_kfunc_ids_dispatch)
BTF_ID_FLAGS(func, scx_bpf_dispatch_nr_slots)
BTF_ID_FLAGS(func, scx_bpf_dispatch_cancel)
BTF_ID_FLAGS(func, scx_bpf_dsq_move_to_local)""",
"""__bpf_kfunc bool scx_bpf_consume(u64 dsq_id)
{
	return scx_bpf_dsq_move_to_local(dsq_id);
}

__bpf_kfunc_end_defs();

BTF_KFUNCS_START(scx_kfunc_ids_dispatch)
BTF_ID_FLAGS(func, scx_bpf_dispatch_nr_slots)
BTF_ID_FLAGS(func, scx_bpf_dispatch_cancel)
BTF_ID_FLAGS(func, scx_bpf_dsq_move_to_local)
BTF_ID_FLAGS(func, scx_bpf_consume)""",
"scx_bpf_consume",
)

open(p, "w").write(t)
PY2
	echo "sched_ext: 6.12 kfunc aliases (scx_bpf_dispatch, scx_bpf_consume) added"
elif [ "$HMBIRD" != 1 ] && grep -q 'op13: 6.12 sched_ext kfunc aliases' "$SCX_EXT"; then
	echo "prep_common: OP13_HMBIRD=0 but $SCX_EXT still contains 6.12 sched_ext kfunc aliases; start from a clean src/common checkout" >&2
	exit 1
fi

# 为 ACK 原生 coresight-funnel.c / coresight-replicator.c 适配 SM8750：
# 1. 移除 probe 阶段的 MMIO 写操作（coresight_clear_self_claim_tag / replicator_reset）：
#    SM8750 的 sun-coresight.dtsi 包含 qcom,duplicate-funnel 与 CPU 集群电源域/XPU 保护节点，
#    probe 阶段直接写 CS_UNLOCK / CORESIGHT_CLAIMCLR 会立刻触发硬件 XPU/NoC 异常掉入 900E。
# 2. 保留 .prepare 回调：防止 6.18 PM 核心将仅注册 runtime 回调的设备视为 no_pm_callbacks，
#    避免 GPU CoreSight 消费者否决 direct-complete 时引起 smart suspend 时钟状态错位。
# 全部改动仅涉及驱动内部 static/probe 路径，不导出 KMI 符号，零 ABI 影响。
CF=$C/drivers/hwtracing/coresight/coresight-funnel.c
if ! grep -q 'op13: skip boot-time MMIO claim clear' "$CF"; then
	python3 -I - "$CF" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
claim_old = "\t\tcoresight_clear_self_claim_tag(&desc.access);\n"
claim_new = "\t\t/* op13: skip boot-time MMIO claim clear on SM8750 (prevents 900E XPU fault) */\n"
assert t.count(claim_old) == 1, "coresight-funnel.c: clear_self_claim_tag anchor"
t = t.replace(claim_old, claim_new, 1)
if "funnel_prepare" not in t:
    pm_old = "static const struct dev_pm_ops funnel_dev_pm_ops = {\n"
    pm_new = (
        "#ifdef CONFIG_PM_SLEEP\n"
        "static int funnel_prepare(struct device *dev)\n"
        "{\n"
        "\t/* Allow direct-complete, but preserve the runtime state if a\n"
        "\t * consumer needs system resume. Only runtime PM gates the clocks.\n"
        "\t */\n"
        "\treturn pm_runtime_suspended(dev);\n"
        "}\n"
        "#endif\n\n"
        "static const struct dev_pm_ops funnel_dev_pm_ops = {\n"
        "#ifdef CONFIG_PM_SLEEP\n"
        "\t.prepare = funnel_prepare,\n"
        "#endif\n"
    )
    assert t.count(pm_old) == 1, "coresight-funnel.c: funnel_dev_pm_ops anchor"
    t = t.replace(pm_old, pm_new, 1)
open(p, "w").write(t)
PY
	echo "coresight-funnel: SM8750 probe MMIO guard + PM prepare callback applied"
fi

CR=$C/drivers/hwtracing/coresight/coresight-replicator.c
if ! grep -q 'op13: skip boot-time MMIO claim clear' "$CR"; then
	python3 -I - "$CR" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
for old, new, label in (
    (
        "static void replicator_reset(struct replicator_drvdata *drvdata)\n",
        "static __maybe_unused void replicator_reset(struct replicator_drvdata *drvdata)\n",
        "replicator_reset decl",
    ),
    (
        "\t\tcoresight_clear_self_claim_tag(&desc.access);\n",
        "\t\t/* op13: skip boot-time MMIO claim clear on SM8750 (prevents 900E XPU fault) */\n",
        "clear_self_claim_tag",
    ),
    (
        "\treplicator_reset(drvdata);\n",
        "\t/* op13: skip boot-time MMIO reset on SM8750 cluster-PD replicators */\n",
        "replicator_reset call",
    ),
    (
        "static const struct dev_pm_ops replicator_dev_pm_ops = {\n",
        "#ifdef CONFIG_PM_SLEEP\n"
        "static int replicator_prepare(struct device *dev)\n"
        "{\n"
        "\treturn pm_runtime_suspended(dev);\n"
        "}\n"
        "#endif\n\n"
        "static const struct dev_pm_ops replicator_dev_pm_ops = {\n"
        "#ifdef CONFIG_PM_SLEEP\n"
        "\t.prepare = replicator_prepare,\n"
        "#endif\n",
        "replicator_dev_pm_ops",
    ),
):
    assert t.count(old) == 1, f"coresight-replicator.c: {label} anchor"
    t = t.replace(old, new, 1)
open(p, "w").write(t)
PY
	echo "coresight-replicator: SM8750 probe MMIO guard + PM prepare callback applied"
fi

# 可选的 bring-up 日志器（仅当 OP13_LOGGER=1 时启用，实现见 tools/prep_logger.sh）
[ "$LOGGER" = 1 ] && bash "$ROOT/tools/prep_logger.sh" "$C"

# 按独立开关应用性能调优补丁与参数（OP13_BBR3/ADIOS/AUTOFDO/BACKPORTS/MEMCOMP；
# OP13_STRICT_GKI=1 时自动使用零偏移兼容版 BBRv3 并跳过改变网络/管道 ABI 的补丁）
if [ "$BBR3$ADIOS$AUTOFDO$BACKPORTS$MEMCOMP" != "00000" ]; then
	if [ "$STRICT_GKI" = 1 ]; then
		python3 -I "$ROOT/tools/perf_tune.py" "$C" "$ROOT/perf" --strict-gki
	else
		python3 -I "$ROOT/tools/perf_tune.py" "$C" "$ROOT/perf"
	fi
fi

# 内置 initramfs（6.18 模块层）在 bootloader 传入的 ramdisk 之后解压，确保覆盖原厂模块
python3 -I - "$REF" "$C" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import k618_ports as p
for name, edits in p.CHANGES:
    if name == 'initramfs_last':
        print('initramfs_last:', p.apply_change(sys.argv[2], name, edits))
PY

printf '%s\n' "$STAMP" > "$STAMP_FILE"
