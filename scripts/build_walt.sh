#!/bin/bash
# build_walt.sh: WALT -- Qualcomm's window-assisted load tracking scheduler and its "walt" cpufreq
# governor (sched-walt), with OnePlus' yield penalty (sched-penalty) -- the two modules the stock
# phone loads first in its first stage.
#
# sched-walt: the SM8850 SoC repo's WALT (6.12; it knows sun: walt_config.c's "SUN"), with OnePlus'
# options (its registry entry in kernel/sched/walt/modules.bzl). It calls into OnePlus' scheduler
# modules (sched_assist, frame_boost, task_overload, cpufreq_bouncing), built by build_vendor.sh, so
# it is built after them, out of the SoC tree; the SoC modules themselves stay built without
# CONFIG_SCHED_WALT (configs/op13_overrides.bzl), against walt.h's stubs, as before.
# sched-penalty: the OnePlus 13's own (its 6.6 vendor kernel's penalty.c), against WALT's headers.
# oplus_bsp_close_loop: OnePlus' CPU close loop, the OnePlus 13's (a Makefile-only module), against
# WALT's headers and the close-loop callbacks walt_fix.py brings over from the OnePlus 13's own WALT.
#
# Run by build_vendor.sh, once OnePlus' modules it needs are built: OnePlus' modules and SoC modules
# still to be tried there link against it (schedinfo: walt_rq; hung_task_enh, cpu_mpam: WALT's task
# data).
#
# Modules in out/waltmods, their names in out/waltmods.list: build_bootimg.sh treats them as drivers
# new to the boot (boot.img holds them, boot-full.img loads them at the end of the batch). Logs in
# out/walt-log. A module that does not build is left out (the image is made without it).
set -e
. "$(dirname "$0")/env.sh"
W=$ROOT/out/walt
OUTM=$ROOT/out/waltmods
LOG=$ROOT/out/walt-log
# `build_walt.sh hmbird`: HMBird II's oplus_bsp_sched_ext alone (below), next to the WALT a full run
# built -- build_vendor.sh runs it after its second chances: it links against oplus_locking_strategy
# (g_opt_enable), which the OnePlus 13's tree builds only there, after WALT (test-88 had it undefined)
MODE=${1:-}
[ -f "$S/Module.symvers" ] || { echo "build_walt: build the SoC modules first"; exit 1; }
CONF=$W/soc-autoconf.h
if [ "$MODE" = hmbird ]; then
	[ -f "$W/walt/Module.symvers" ] && [ -f "$CONF" ] || { echo "build_walt: hmbird: no WALT built"; exit 1; }
else
	rm -rf "$W" "$OUTM" "$LOG" && mkdir -p "$W/inc/linux" "$OUTM" "$LOG"
	: > "$ROOT/out/waltmods.list"
	cp -r "$S/kernel/sched/walt" "$W/walt"
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$W/walt"
	python3 -I "$ROOT/scripts/walt_fix.py" "$W/walt"
	git -C "$ROOT" apply --directory="${W#"$ROOT"/}/walt" "$ROOT/scripts/walt-ds-sched.patch"
	# its trace header names its directory from the kernel's include/trace (../../kernel/sched/walt): here
	sed -i -E "s#(define[[:space:]]+TRACE_INCLUDE_PATH[[:space:]]+)\.[^[:space:]]*#\1$W/walt#" "$W"/walt/*.h
	soc_autoconf "$CONF"
	OMRG=$(find "$ROOT/out/vendor" -path '*cpu/oplus_omrg/oplus_omrg.h' 2>/dev/null | head -1)
	[ -n "$OMRG" ] && ln -sfn "$OMRG" "$W/inc/linux/oplus_omrg.h"
fi
# (and the late SoC modules', there in hmbird mode)
SYMS="$S/Module.symvers $(find "$ROOT/out/vendor" "$ROOT/out/oplus" "$ROOT/out/extra" "$ROOT/out/soc-late" -name Module.symvers 2>/dev/null | tr '\n' ' ') $(ls "$ROOT"/out/tp-log/*.symvers 2>/dev/null | tr '\n' ' ')"
# OnePlus' options for WALT (modules.bzl's copts) and its headers by OnePlus' paths
# (and the CPU close loop's callbacks: the OnePlus 13's WALT has them, its oplus_bsp_close_loop uses them)
COPTS="-DCONFIG_OPLUS_ADD_CORE_CTRL_MASK -DCONFIG_OPLUS_FEATURE_SCHED_ASSIST -DCONFIG_OPLUS_SCHED_HALT_MASK_PRT -DCONFIG_OPLUS_FEATURE_FRAME_BOOST -DCONFIG_OPLUS_FEATURE_SCHED_EXT -DCONFIG_OPLUS_FEATURE_GEAS -DCONFIG_OPLUS_FEATURE_CPU_CLOSE_LOOP"
# OnePlus' scheduler headers (sa_fair.h, frame_group.h, ... and the per-task struct they reach) from
# the tree OnePlus' sched_assist was built from (build_vendor.sh builds the whole group from one): the
# OnePlus 13's as build_vendor.sh prepared it, else the OnePlus 15's
CPU=$ROOT/src/mods8850/vendor/oplus/kernel/cpu
if find "$ROOT/out/vendor/op13/obj" -name oplus_bsp_sched_assist.ko 2>/dev/null | grep -q . \
		&& [ -f "$ROOT/out/vendormods/oplus_bsp_sched_assist.ko" ]; then
	CPU=$ROOT/out/vendor/op13/tree/vendor/oplus/kernel/cpu
fi
echo "build_walt: OnePlus' scheduler headers from $CPU"
# ... ahead of the SoC tree's include/: its sched_assist/ and frame_boost/ are links to the OnePlus
# 15's sources (sa_fair.h: android_rvh_replace_next_task_fair_handler(), the per-task struct). WALT
# was built against those with the OnePlus 13's sched_assist loaded (test-62): its call of the
# OnePlus 13's handler, which took two more arguments, corrupted its stack at the first pick
[ "$MODE" = hmbird ] || oplus_overlay "$W/oinc" "${CPU%/kernel/cpu}"
INCS="-nostdinc -I$W/oinc -I$S/include -I$W/inc -I$CPU/sched -I$CPU -idirafter $C"
# kmake <dir> <log> <extra symbols>
kmake() {
	set +e
	"${KMAKE[@]}" M="$1" modules -j"$J" KBUILD_EXTRA_SYMBOLS="$3" NOSTDINC_FLAGS="$INCS" \
		KCFLAGS="-Wno-error -include $CONF" > "$2" 2>&1
	local rc=$?
	set -e
	return $rc
}

# oplus_bsp_sched_ext: HMBird II, OnePlus' sched_ext scheduler driver (src/hmbird: OnePlus' OnePlus 15
# release ported to 6.18 and ColorOS 17 by Shaosu), in place of the OnePlus 13's (a /proc-only stub).
# The scheduler itself is ColorOS' plugin, libhmbirdm.so, which its oplusHmbirdBpfManager loads on a
# 6.12 or 6.18 kernel; without it this module stays idle. Its sources include the kernel's
# kernel/sched/sched.h one directory above themselves: a link there. Built in hmbird mode (above), with
# WALT on (CONFIG_SCHED_WALT, as its Kbuild) and against OnePlus' scheduler headers above
hmbird() {
	HB=$W/oplus_bsp_sched_ext
	rm -rf "$HB"
	cp -r "$ROOT/src/hmbird/vendor_ext/oplus_bsp_sched_ext" "$HB"
	ln -sfn "$C/kernel" "$W/kernel"
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$HB"
	git -C "$ROOT" apply --directory="${HB#"$ROOT"/}" "$ROOT/scripts/hmbird-scx-detach.patch"
	# Fix cfg_cpus() in hmbird_II_sysctl.c: avoid uninitialized upper 32 bits from proc_dointvec
	# into unsigned long, do not sleep under raw_spin_lock, validate against cpu_possible_mask,
	# and treat idempotent writes (val == old_val, e.g. gameopt writing 0xf0/0x0 at boot) cleanly.
	python3 -I - "$HB/hmbird_II/hmbird_II_sysctl.c" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = """\traw_spin_lock(&cfg_cpus_lock);
\tif (!write) {
\t\tif (data == &cpus_reserved) {
\t\t\tret = scnprintf(buf, sizeof(buf), "cpus_reserved=0x%lx", old_val);
\t\t} else {
\t\t\tret = scnprintf(buf, sizeof(buf), "cpus_exclusive=0x%lx", old_val);
\t\t}
\t\tif (ret < 0) {
\t\t\tret = -EFAULT;
\t\t\tgoto unlock;
\t\t}
\t\ttmp.data = &buf;
\t\ttmp.maxlen = sizeof(buf);
\t\tret = proc_dostring(&tmp, write, buffer, lenp, ppos);
\t} else {
\t\ttmp.data = &val;
\t\ttmp.maxlen = sizeof(val);
\t\tret = proc_dointvec(&tmp, write, buffer, lenp, ppos);
\t\tif (ret || val == old_val) {
\t\t\tHMBIRD_SYSCTL_WARN("cfg_cpus val %lx not set, ret %d\\n", val, ret);
\t\t\tgoto unlock;
\t\t}
\t\t*data = val;
\t\tif (cpus_reserved & cpus_exclusive) {
\t\t\tHMBIRD_SYSCTL_WARN("cpus reserved %lx and exclusive %lx might conflict.\\n",
\t\t\tcpus_reserved, cpus_exclusive);
\t\t}
\t}"""
new = """\traw_spin_lock(&cfg_cpus_lock);
\tif (!write) {
\t\tif (data == &cpus_reserved) {
\t\t\tret = scnprintf(buf, sizeof(buf), "cpus_reserved=0x%lx", old_val);
\t\t} else {
\t\t\tret = scnprintf(buf, sizeof(buf), "cpus_exclusive=0x%lx", old_val);
\t\t}
\t\traw_spin_unlock(&cfg_cpus_lock);
\t\tif (ret < 0)
\t\t\treturn -EFAULT;
\t\ttmp.data = &buf;
\t\ttmp.maxlen = sizeof(buf);
\t\treturn proc_dostring(&tmp, write, buffer, lenp, ppos);
\t} else {
\t\tunsigned int val_u32 = 0;
\t\tunsigned long valid_mask = cpumask_bits(cpu_possible_mask)[0];

\t\ttmp.data = &val_u32;
\t\ttmp.maxlen = sizeof(val_u32);
\t\traw_spin_unlock(&cfg_cpus_lock);
\t\tret = proc_dointvec(&tmp, write, buffer, lenp, ppos);
\t\traw_spin_lock(&cfg_cpus_lock);
\t\tif (ret) {
\t\t\tHMBIRD_SYSCTL_WARN("cfg_cpus val %x not set, ret %d\\n", val_u32, ret);
\t\t\tgoto unlock;
\t\t}
\t\tval = val_u32;
\t\tif (val & ~valid_mask) {
\t\t\tHMBIRD_SYSCTL_WARN("cfg_cpus val %lx exceeds possible mask %lx\\n", val, valid_mask);
\t\t\tret = -EINVAL;
\t\t\tgoto unlock;
\t\t}
\t\tif (val == *data)
\t\t\tgoto unlock;
\t\t*data = val;
\t\tif (cpus_reserved & cpus_exclusive) {
\t\t\tHMBIRD_SYSCTL_WARN("cpus reserved %lx and exclusive %lx might conflict.\\n",
\t\t\tcpus_reserved, cpus_exclusive);
\t\t}
\t}"""
assert t.count(old) == 1, "hmbird_II_sysctl.c: cfg_cpus anchor"
open(p, "w").write(t.replace(old, new, 1))
PY
	# Built-in 6.18 HMBird II boot-start (ctl.start oplusHmbirdBpfManager) and game_pid auto-attach:
	# ColorOS OPD2413 ships 6.6-era COSA game configs without "bpf":1 even though gameopt-service
	# already feeds /proc/game_opt/game_pid and /proc/sys/hmbird_II/* hints. Expose /proc/sys/hmbird_II/auto_attach
	# (0=off, 1=auto on game_pid [default], 2=force) and manage ATTACH/DETACH + hmbird/walt governor in kernel.
	# Also fix hb_bpf_cpuperf_set() remote-CPU rq_clock() WARN_ON_ONCE in hmbird_kfunc.c.
	python3 -I - "$HB/hmbird_dfx.c" "$HB/hmbird_op16_compat.c" "$HB/hmbird_kfunc.c" <<'PY'
import sys

dfx_p, compat_p, kfunc_p = sys.argv[1], sys.argv[2], sys.argv[3]

kf = open(kfunc_p).read()
kf_old = (
    "\trcu_read_lock_sched_notrace();\n"
    "\tcpufreq_update_util(rq, flags | HMBIRD_CPUFREQ_MAGIC_BIT);\n"
    "\trcu_read_unlock_sched_notrace();\n"
)
kf_new = (
    "\trcu_read_lock_sched_notrace();\n"
    "\t{\n"
    "\t\tstruct update_util_data *data = rcu_dereference_sched(\n"
    "\t\t\t*per_cpu_ptr(&cpufreq_update_util_data, cpu));\n"
    "\t\tif (data)\n"
    "\t\t\tdata->func(data, READ_ONCE(rq->clock),\n"
    "\t\t\t\t   flags | HMBIRD_CPUFREQ_MAGIC_BIT);\n"
    "\t}\n"
    "\trcu_read_unlock_sched_notrace();\n"
)
assert kf.count(kf_old) == 1, "hmbird_kfunc.c: cpuperf_set anchor"
open(kfunc_p, "w").write(kf.replace(kf_old, kf_new, 1))

dfx = open(dfx_p).read()
if "hmbird_get_manager_pid" not in dfx:
    dfx += """
pid_t hmbird_get_manager_pid(void)
{
\treturn g_manager_hb ? READ_ONCE(g_manager_hb->pid) : 0;
}
"""
    open(dfx_p, "w").write(dfx)

t = open(compat_p).read()
inc_anchor = "#include <linux/vmalloc.h>\n"
inc_add = (
    "#include <linux/vmalloc.h>\n"
    "#include <linux/cred.h>\n"
    "#include <linux/ctype.h>\n"
    "#include <linux/fs.h>\n"
    "#include <linux/module.h>\n"
    "#include <linux/mutex.h>\n"
    "#include <linux/net.h>\n"
    "#include <linux/pid.h>\n"
    "#include <linux/socket.h>\n"
    "#include <linux/un.h>\n"
    "#include <linux/workqueue.h>\n"
    "#include <net/sock.h>\n"
    "\n"
    "MODULE_IMPORT_NS(\"ANDROID_GKI_VFS_internal_I_am_really_a_filesystem_and_am_NOT_a_driver\");\n"
    "extern pid_t hmbird_get_manager_pid(void);\n"
)
assert t.count(inc_anchor) == 1, "hmbird_op16_compat.c: include anchor"
t = t.replace(inc_anchor, inc_add, 1)

table_anchor = """\t{
\t\t.procname = "qos_min_boost_khz",
\t\t.data = &hb_qos_min_boost_khz,
\t\t.maxlen = sizeof(unsigned int),
\t\t.mode = 0666,
\t\t.proc_handler = proc_dointvec,
\t},"""
table_new = table_anchor + """
\t{
\t\t.procname = "auto_attach",
\t\t.data = &hb_auto_attach,
\t\t.maxlen = sizeof(unsigned int),
\t\t.mode = 0666,
\t\t.proc_handler = hb_auto_attach_handler,
\t},"""
assert t.count(table_anchor) == 1, "hmbird_op16_compat.c: table anchor"

auto_code = r'''
#define HB_PROP_MSG_SETPROP2 0x00020001U
#define HB_CMD_ATTACH        0x20000000U
#define HB_CMD_DETACH        0x10000000U

static unsigned int hb_auto_attach = 1;
static DEFINE_MUTEX(hb_auto_lock);
static bool hb_auto_attached;
static char hb_attached_pkg[40];
static int hb_boot_retries;
static struct delayed_work hb_boot_start_work;
static struct delayed_work hb_auto_work;

static int hb_setprop_ctl_start_manager(void)
{
	static const char name[] = "ctl.start";
	static const char val[] = "oplusHmbirdBpfManager";
	struct socket *sock = NULL;
	struct sockaddr_un addr;
	struct msghdr mhdr;
	struct kvec iov;
	u8 req[4 + 4 + sizeof(name) - 1 + 4 + sizeof(val) - 1];
	__le32 v, res = 0;
	size_t off = 0;
	int ret;

	ret = sock_create_kern(&init_net, AF_UNIX, SOCK_STREAM, 0, &sock);
	if (ret < 0)
		return ret;

	sock->sk->sk_rcvtimeo = 2 * HZ;
	sock->sk->sk_sndtimeo = 2 * HZ;

	memset(&addr, 0, sizeof(addr));
	addr.sun_family = AF_UNIX;
	strscpy(addr.sun_path, "/dev/socket/property_service", sizeof(addr.sun_path));

	ret = kernel_connect(sock, (struct sockaddr *)&addr,
			     offsetof(struct sockaddr_un, sun_path) + strlen(addr.sun_path) + 1, 0);
	if (ret < 0)
		goto out;

	v = cpu_to_le32(HB_PROP_MSG_SETPROP2);
	memcpy(req + off, &v, 4); off += 4;
	v = cpu_to_le32(sizeof(name) - 1);
	memcpy(req + off, &v, 4); off += 4;
	memcpy(req + off, name, sizeof(name) - 1); off += sizeof(name) - 1;
	v = cpu_to_le32(sizeof(val) - 1);
	memcpy(req + off, &v, 4); off += 4;
	memcpy(req + off, val, sizeof(val) - 1); off += sizeof(val) - 1;

	memset(&mhdr, 0, sizeof(mhdr));
	iov.iov_base = req;
	iov.iov_len = off;
	ret = kernel_sendmsg(sock, &mhdr, &iov, 1, off);
	if (ret < 0)
		goto out;

	memset(&mhdr, 0, sizeof(mhdr));
	iov.iov_base = &res;
	iov.iov_len = sizeof(res);
	ret = kernel_recvmsg(sock, &mhdr, &iov, 1, sizeof(res), 0);
	if (ret == sizeof(res))
		ret = (le32_to_cpu(res) == 0) ? 0 : -EIO;
	else if (ret >= 0)
		ret = 0;
out:
	sock_release(sock);
	return ret;
}

static int hb_socket_cmd(u32 cmd_bit, const char *pkg)
{
	struct socket *sock = NULL;
	struct sockaddr_un addr;
	struct msghdr mhdr;
	struct kvec iov;
	struct cred *sys_cred;
	const struct cred *old_cred = NULL;
	char msg[64], resp[96];
	char *sp;
	int len, ret, rc = -EIO;

	ret = sock_create_kern(&init_net, AF_UNIX, SOCK_SEQPACKET, 0, &sock);
	if (ret < 0)
		return ret;

	sock->sk->sk_rcvtimeo = 3 * HZ;
	sock->sk->sk_sndtimeo = 3 * HZ;

	memset(&addr, 0, sizeof(addr));
	addr.sun_family = AF_UNIX;
	strscpy(addr.sun_path, "/dev/socket/HmbirdBpfManager", sizeof(addr.sun_path));

	/* /dev/socket/HmbirdBpfManager is 0660 system:system; match DAC uid/gid without needing CAP_DAC_OVERRIDE */
	sys_cred = prepare_kernel_cred(current);
	if (sys_cred) {
		sys_cred->uid = sys_cred->euid = sys_cred->suid = sys_cred->fsuid = KUIDT_INIT(1000);
		sys_cred->gid = sys_cred->egid = sys_cred->sgid = sys_cred->fsgid = KGIDT_INIT(1000);
		old_cred = override_creds(sys_cred);
	}
	ret = kernel_connect(sock, (struct sockaddr *)&addr,
			     offsetof(struct sockaddr_un, sun_path) + strlen(addr.sun_path) + 1, 0);
	if (old_cred) {
		revert_creds(old_cred);
		put_cred(sys_cred);
	}
	if (ret < 0)
		goto out;

	len = scnprintf(msg, sizeof(msg), "%u %s", cmd_bit, pkg);
	memset(&mhdr, 0, sizeof(mhdr));
	iov.iov_base = msg;
	iov.iov_len = len;
	ret = kernel_sendmsg(sock, &mhdr, &iov, 1, len);
	if (ret < 0)
		goto out;

	memset(resp, 0, sizeof(resp));
	memset(&mhdr, 0, sizeof(mhdr));
	iov.iov_base = resp;
	iov.iov_len = sizeof(resp) - 1;
	ret = kernel_recvmsg(sock, &mhdr, &iov, 1, sizeof(resp) - 1, 0);
	if (ret <= 0) {
		ret = ret < 0 ? ret : -EIO;
		goto out;
	}
	resp[ret] = '\0';
	sp = strrchr(resp, ' ');
	if (sp && kstrtoint(strim(sp + 1), 10, &rc) == 0)
		ret = (rc == 0) ? 0 : -EIO;
	else
		ret = -EPROTO;
out:
	sock_release(sock);
	return ret;
}

static void hb_set_governors(const char *gov)
{
	unsigned int cpu;
	size_t len = strlen(gov);

	for_each_online_cpu(cpu) {
		struct cpufreq_policy *pol = cpufreq_cpu_get(cpu);
		bool is_leader;
		char path[80];
		struct file *f;
		loff_t pos = 0;

		if (!pol)
			continue;
		is_leader = (pol->cpu == cpu);
		cpufreq_cpu_put(pol);
		if (!is_leader)
			continue;

		scnprintf(path, sizeof(path),
			  "/sys/devices/system/cpu/cpufreq/policy%u/scaling_governor", cpu);
		f = filp_open(path, O_WRONLY, 0);
		if (IS_ERR(f))
			continue;
		kernel_write(f, gov, len, &pos);
		filp_close(f, NULL);
	}
}

static pid_t hb_read_game_pid(char *pkg, size_t pkg_sz)
{
	struct file *f;
	char buf[64];
	loff_t pos = 0;
	ssize_t n;
	int pid = -1;
	struct task_struct *t;
	bool alive = false;
	size_t i;

	f = filp_open("/proc/game_opt/game_pid", O_RDONLY, 0);
	if (IS_ERR(f))
		return 0;
	n = kernel_read(f, buf, sizeof(buf) - 1, &pos);
	filp_close(f, NULL);
	if (n <= 0)
		return 0;
	buf[n] = '\0';

	if (sscanf(buf, "game_pid=%d", &pid) != 1 || pid <= 0)
		return 0;

	rcu_read_lock();
	t = pid_task(find_vpid(pid), PIDTYPE_PID);
	if (t && !READ_ONCE(t->exit_state)) {
		strscpy(pkg, t->comm, pkg_sz);
		alive = true;
	}
	rcu_read_unlock();
	if (!alive)
		return 0;

	for (i = 0; pkg[i]; i++) {
		if (!isprint((unsigned char)pkg[i]) || isspace((unsigned char)pkg[i]))
			pkg[i] = '_';
	}
	if (!pkg[0])
		strscpy(pkg, "game", pkg_sz);
	return pid;
}

static void hb_boot_start_work_fn(struct work_struct *work)
{
	int ret;

	if (hmbird_get_manager_pid() > 0) {
		pr_info("hmbird_op16: oplusHmbirdBpfManager running (pid=%d)\n",
			hmbird_get_manager_pid());
		return;
	}

	ret = hb_setprop_ctl_start_manager();
	pr_info("hmbird_op16: ctl.start oplusHmbirdBpfManager ret=%d (try %d)\n",
		ret, hb_boot_retries + 1);

	if (++hb_boot_retries < 16)
		queue_delayed_work(system_unbound_wq, &hb_boot_start_work, 5 * HZ);
}

static void hb_auto_work_fn(struct work_struct *work)
{
	unsigned int mode = READ_ONCE(hb_auto_attach);
	bool scx_on;
	bool want = false;
	char pkg[40] = { 0 };
	pid_t pid = 0;
	int ret;

	mutex_lock(&hb_auto_lock);
	scx_on = atomic_read(&__hb_ops_enabled) != 0;

	if (mode == 2) {
		want = true;
		strscpy(pkg, "kernel.force", sizeof(pkg));
	} else if (mode == 1) {
		pid = hb_read_game_pid(pkg, sizeof(pkg));
		want = (pid > 0);
	}

	if (hb_auto_attached && !scx_on) {
		hb_set_governors("walt");
		hb_auto_attached = false;
		hb_attached_pkg[0] = '\0';
		pr_info("hmbird_op16: sched_ext detached externally, restored walt\n");
	}

	if (want && !hb_auto_attached && !scx_on) {
		if (hmbird_get_manager_pid() <= 0) {
			hb_setprop_ctl_start_manager();
		} else {
			ret = hb_socket_cmd(HB_CMD_ATTACH, pkg);
			if (ret == 0) {
				hb_auto_attached = true;
				strscpy(hb_attached_pkg, pkg, sizeof(hb_attached_pkg));
				hb_set_governors("hmbird");
				pr_info("hmbird_op16: auto-attached hmbird_II for %s (pid=%d)\n",
					pkg, pid);
			} else {
				pr_warn_ratelimited("hmbird_op16: auto-attach %s failed (%d)\n",
						    pkg, ret);
			}
		}
	} else if (!want && hb_auto_attached) {
		hb_set_governors("walt");
		if (scx_on) {
			ret = hb_socket_cmd(HB_CMD_DETACH,
					    hb_attached_pkg[0] ? hb_attached_pkg : "game");
			if (ret)
				pr_warn("hmbird_op16: auto-detach %s ret=%d\n",
					hb_attached_pkg, ret);
		}
		pr_info("hmbird_op16: auto-detached hmbird_II (%s)\n", hb_attached_pkg);
		hb_auto_attached = false;
		hb_attached_pkg[0] = '\0';
	}
	mutex_unlock(&hb_auto_lock);

	if (READ_ONCE(hb_auto_attach) != 0 || hb_auto_attached)
		queue_delayed_work(system_unbound_wq, &hb_auto_work, msecs_to_jiffies(1500));
}

static int hb_auto_attach_handler(const struct ctl_table *table, int write,
				  void *buffer, size_t *lenp, loff_t *ppos)
{
	int ret = proc_dointvec(table, write, buffer, lenp, ppos);

	if (!ret && write) {
		if (hb_auto_attach > 2)
			hb_auto_attach = 1;
		mod_delayed_work(system_unbound_wq, &hb_auto_work, 0);
	}
	return ret;
}
'''

scx_anchor = "static struct ctl_table hb_op16_ii_table[] = {"
assert t.count(scx_anchor) == 1, "hmbird_op16_compat.c: table decl anchor"
t = t.replace(scx_anchor, auto_code + "\n" + scx_anchor, 1)
t = t.replace(table_anchor, table_new, 1)

init_anchor = '\tpr_info("hmbird_op16: scx_entity pool, sysctls, and tp_btf (9) initialized\\n");\n'
init_new = (
    '\tINIT_DELAYED_WORK(&hb_boot_start_work, hb_boot_start_work_fn);\n'
    '\tINIT_DEFERRABLE_WORK(&hb_auto_work, hb_auto_work_fn);\n'
    '\tqueue_delayed_work(system_unbound_wq, &hb_boot_start_work, 25 * HZ);\n'
    '\tqueue_delayed_work(system_unbound_wq, &hb_auto_work, 30 * HZ);\n'
    + init_anchor
)
assert t.count(init_anchor) == 1, "hmbird_op16_compat.c: init anchor"
t = t.replace(init_anchor, init_new, 1)

exit_anchor = "void hmbird_op16_compat_exit(void)\n{\n"
exit_new = (
    "void hmbird_op16_compat_exit(void)\n{\n"
    "\tcancel_delayed_work_sync(&hb_boot_start_work);\n"
    "\tcancel_delayed_work_sync(&hb_auto_work);\n"
)
assert t.count(exit_anchor) == 1, "hmbird_op16_compat.c: exit anchor"
t = t.replace(exit_anchor, exit_new, 1)

open(compat_p, "w").write(t)
PY
	# its Kbuild's object list; its include paths (its author's build tree) are this build's
	sed -i '/^ccflags-y/,$d' "$HB/Kbuild"
	echo "ccflags-y += -I\$(src) -I\$(src)/hmbird_II -I\$(src)/hmbird_CameraScene -I$CPU -I$CPU/sched/sched_assist -I$CPU/sched/frame_boost -I$W/walt -DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM=1 -DCONFIG_SCHED_WALT=1 $COPTS" >> "$HB/Kbuild"
	grep -q '^oplus_bsp_sched_ext-y' "$HB/Kbuild" || { echo "build_walt: src/hmbird's Kbuild has no object list"; exit 1; }
	if kmake "$HB" "$LOG/oplus_bsp_sched_ext.log" "$SYMS $W/walt/Module.symvers" && [ -f "$HB/oplus_bsp_sched_ext.ko" ]; then
		# the OnePlus 13's stub, built by build_vendor.sh, makes way
		rm -f "$ROOT/out/vendormods/oplus_bsp_sched_ext.ko"
		sed -i '/^oplus_bsp_sched_ext$/d' "$ROOT/out/vendormods.list" 2> /dev/null || true
		cp "$HB/oplus_bsp_sched_ext.ko" "$OUTM/"
		grep -qxF oplus_bsp_sched_ext "$ROOT/out/waltmods.list" ||
			echo oplus_bsp_sched_ext >> "$ROOT/out/waltmods.list"
		echo "build_walt: oplus_bsp_sched_ext: built (HMBird II, $(git -C "$ROOT/src/hmbird" rev-parse --short HEAD))"
	else
		echo "build_walt: oplus_bsp_sched_ext: FAILED (HMBird II; the OnePlus 13's stub stays)"
		grep -E ': (fatal )?error: |^ERROR: modpost|WARNING: modpost: .*undefined' "$LOG/oplus_bsp_sched_ext.log" | sed -E "s|$W/||" | sort -u | head -40 || true
		rc=1
	fi
}

if [ "$MODE" = hmbird ]; then
	rc=0
	hmbird
	echo "build_walt: $(ls "$OUTM" | tr '\n' ' ')"
	exit $rc
fi

# sched-walt: its objects as its registry entry lists them
OBJS=$(python3 -I - "$S/kernel/sched/walt/modules.bzl" <<'PY'
import re, sys
t = open(sys.argv[1]).read()
m = re.search(r'name = "kernel/sched/walt/sched-walt",.*?srcs = \[(.*?)\]', t, re.S)
print(" ".join(s.split("/")[-1][:-2] + ".o" for s in re.findall(r'"([^"]+\.c)"', m.group(1))))
PY
)
{
	echo "obj-m += sched-walt.o"
	echo "sched-walt-y := $OBJS"
	echo "ccflags-y += -I\$(src) -DCONFIG_SCHED_WALT_MODULE=1 $COPTS"
} > "$W/walt/Kbuild"
if kmake "$W/walt" "$LOG/sched-walt.log" "$SYMS" && [ -f "$W/walt/sched-walt.ko" ]; then
	cp "$W/walt/sched-walt.ko" "$OUTM/"
	echo sched-walt >> "$ROOT/out/waltmods.list"
	echo "build_walt: sched-walt: built ($(grep -c ' warning: ' "$LOG/sched-walt.log") warnings)"
else
	echo "build_walt: sched-walt: FAILED"
	grep -E ': (fatal )?error: |^ERROR: modpost|WARNING: modpost: .*undefined' "$LOG/sched-walt.log" | sed -E "s|$W/||" | sort -u | head -40 || true
	exit 1
fi

rc=0
# sched-penalty: the OnePlus 13's own, in a directory of its own next to WALT's headers
P=$W/penalty
mkdir -p "$P"
cp "$ROOT/src/msm8750/kernel/sched/walt/penalty."[ch] "$P/"
python3 -I "$ROOT/scripts/vendor_fix618.py" "$P"
{
	echo "obj-m += sched-penalty.o"
	echo "sched-penalty-y := penalty.o"
	echo "ccflags-y += -I\$(src) -I$W/walt -DCONFIG_SCHED_WALT_MODULE=1 $COPTS"
} > "$P/Kbuild"
if kmake "$P" "$LOG/sched-penalty.log" "$SYMS $W/walt/Module.symvers" && [ -f "$P/sched-penalty.ko" ]; then
	cp "$P/sched-penalty.ko" "$OUTM/"
	echo sched-penalty >> "$ROOT/out/waltmods.list"
	echo "build_walt: sched-penalty: built"
else
	echo "build_walt: sched-penalty: FAILED (sched-walt stays)"
	grep -E ': (fatal )?error: |^ERROR: modpost|WARNING: modpost: .*undefined' "$LOG/sched-penalty.log" | sed -E "s|$W/||" | sort -u | head -20 || true
	rc=1
fi

# oplus_bsp_close_loop: the OnePlus 13's, as build_vendor.sh prepared it (its 6.6 -> 6.18 sweeps), else
# from its sources; its include of WALT's header by OnePlus' tree path is WALT's here
CL=$W/close_loop
CLSRC=$ROOT/out/vendor/op13/tree/vendor/oplus/kernel/cpu/close_loop
[ -f "$CLSRC/close_loop.c" ] || CLSRC=$ROOT/src/mods8750/vendor/oplus/kernel/cpu/close_loop
mkdir -p "$CL"
cp "$CLSRC"/*.[ch] "$CL/"
python3 -I "$ROOT/scripts/vendor_fix618.py" "$CL"
sed -i -E 's|#include <(\.\./)*kernel/sched/walt/walt\.h>|#include "walt.h"\t/* op13: WALT (scripts/build_walt.sh) */|' "$CL/close_loop.c"
{
	echo "obj-m += oplus_bsp_close_loop.o"
	echo "oplus_bsp_close_loop-y := close_loop.o"
	echo "ccflags-y += -I\$(src) -I$W/walt -DCONFIG_SCHED_WALT_MODULE=1 $COPTS"
} > "$CL/Kbuild"
if kmake "$CL" "$LOG/oplus_bsp_close_loop.log" "$SYMS $W/walt/Module.symvers" && [ -f "$CL/oplus_bsp_close_loop.ko" ]; then
	cp "$CL/oplus_bsp_close_loop.ko" "$OUTM/"
	echo oplus_bsp_close_loop >> "$ROOT/out/waltmods.list"
	echo "build_walt: oplus_bsp_close_loop: built"
else
	echo "build_walt: oplus_bsp_close_loop: FAILED (WALT stays)"
	grep -E ': (fatal )?error: |^ERROR: modpost|WARNING: modpost: .*undefined' "$LOG/oplus_bsp_close_loop.log" | sed -E "s|$W/||" | sort -u | head -20 || true
	rc=1
fi
echo "build_walt: $(ls "$OUTM" | tr '\n' ' ')"
exit $rc
