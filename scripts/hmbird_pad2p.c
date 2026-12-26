// SPDX-License-Identifier: GPL-2.0-only
/*
 * OPD2413 (ColorOS 16) HMBird II 独立适配层（适配 OnePlus 16 原生 6.18 驱动）：
 * - 开机自动拉起 oplusHmbirdBpfManager（ctl.start）
 * - /proc/sys/hmbird_II/auto_attach（0=关闭/仅官方, 1=自动+管线桥接[默认], 2=强制）
 * - /proc/sys/hmbird_II/perf_mode_req（ColorOS 16 gameopt-service 兼容节点）
 * - 游戏进程自动挂载、hmbird/walt 调频器切换与 SM8750 默认调优
 * - COSA/gameopt pipeline_pids_cpus -> prefer_cpu 管线桥接
 * - 被 reserved/exclusive 困住的多核用户线程精准 cpumask 放宽与安全异步恢复
 * - 100ms 饥饿救援 veto 放松（hmbird_pad2p_waited_too_long）
 */
#include <linux/cpumask.h>
#include <linux/cpufreq.h>
#include <linux/cred.h>
#include <linux/ctype.h>
#include <linux/fs.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/net.h>
#include <linux/pid.h>
#include <linux/sched.h>
#include <linux/socket.h>
#include <linux/sysctl.h>
#include <linux/un.h>
#include <linux/workqueue.h>
#include <net/sock.h>
#include <trace/hooks/sched.h>
#include "../kernel/sched/sched.h"
#include "hmbird_common.h"
#include "hmbird_dfx.h"
#include "hmbird_II/hmbird_II.h"
#include "hmbird_II/hmbird_II_export.h"

MODULE_IMPORT_NS("ANDROID_GKI_VFS_internal_I_am_really_a_filesystem_and_am_NOT_a_driver");

extern pid_t hmbird_get_manager_pid(void);

#define HB_PROP_MSG_SETPROP2 0x00020001U
#define HB_CMD_ATTACH        0x20000000U
#define HB_CMD_DETACH        0x10000000U

static unsigned int hb_auto_attach = 1;
static char hb_perf_mode_req[64] = "0 0 0";
static DEFINE_MUTEX(hb_auto_lock);
static bool hb_auto_attached;
static char hb_attached_pkg[40];
static int hb_boot_retries;
static struct delayed_work hb_boot_start_work;
static struct delayed_work hb_auto_work;
static struct ctl_table_header *hb_pad2p_ii_hdr;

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

struct hb_pipe_pair {
	pid_t tid;
	int cpu;
};

static int hb_read_pipeline(struct hb_pipe_pair *out, int max_nr)
{
	struct file *f;
	char buf[192];
	loff_t pos = 0;
	ssize_t n;
	char *p;
	int cnt = 0;

	f = filp_open("/proc/oplus_scheduler/sched_assist/pipeline_pids_cpus", O_RDONLY, 0);
	if (IS_ERR(f))
		return 0;
	n = kernel_read(f, buf, sizeof(buf) - 1, &pos);
	filp_close(f, NULL);
	if (n <= 0)
		return 0;
	buf[n] = '\0';

	p = buf;
	while (cnt < max_nr) {
		long tid, cpu;
		char *end;

		while (*p && (isspace((unsigned char)*p) || *p == ','))
			p++;
		if (!*p)
			break;
		tid = simple_strtol(p, &end, 10);
		if (end == p)
			break;
		p = end;
		while (*p && (isspace((unsigned char)*p) || *p == ','))
			p++;
		if (!*p)
			break;
		cpu = simple_strtol(p, &end, 10);
		if (end == p)
			break;
		p = end;
		if (tid > 0 && cpu >= 0 && cpu < 8) {
			int j;
			bool dup = false;

			for (j = 0; j < cnt; j++) {
				if (out[j].tid == (pid_t)tid) {
					out[j].cpu = (int)cpu;
					dup = true;
					break;
				}
			}
			if (!dup) {
				out[cnt].tid = (pid_t)tid;
				out[cnt].cpu = (int)cpu;
				cnt++;
			}
		}
	}
	return cnt;
}

static struct task_struct *hb_lookup_game_task(pid_t tid, pid_t game_pid)
{
	struct task_struct *t;

	rcu_read_lock();
	t = pid_task(find_vpid(tid), PIDTYPE_PID);
	if (t && !READ_ONCE(t->exit_state) && t->tgid == game_pid &&
	    tryget_task_struct(t)) {
		rcu_read_unlock();
		return t;
	}
	rcu_read_unlock();
	return NULL;
}

static void hb_write_sysfs_str(const char *path, const char *val)
{
	struct file *f;
	loff_t pos = 0;

	f = filp_open(path, O_WRONLY, 0);
	if (IS_ERR(f))
		return;
	kernel_write(f, val, strlen(val), &pos);
	filp_close(f, NULL);
}

static void hb_boot_start_work_fn(struct work_struct *work)
{
	int ret;

	if (hmbird_get_manager_pid() > 0) {
		pr_info("hmbird_pad2p: oplusHmbirdBpfManager running (pid=%d)\n",
			hmbird_get_manager_pid());
		return;
	}

	ret = hb_setprop_ctl_start_manager();
	pr_info("hmbird_pad2p: ctl.start oplusHmbirdBpfManager ret=%d (try %d)\n",
		ret, hb_boot_retries + 1);

	if (++hb_boot_retries < 30)
		queue_delayed_work(system_unbound_wq, &hb_boot_start_work, 2 * HZ);
}

#include "hmbird_auto.h"

bool hmbird_pad2p_waited_too_long(unsigned long runnable_at)
{
	return hb_waited_too_long(runnable_at);
}

static struct ctl_table hb_pad2p_ii_table[] = {
	{
		.procname	= "auto_attach",
		.data		= &hb_auto_attach,
		.maxlen		= sizeof(unsigned int),
		.mode		= 0644,
		.proc_handler	= hb_auto_attach_handler,
		.extra1		= SYSCTL_ZERO,
		.extra2		= SYSCTL_TWO,
	},
	{
		.procname	= "perf_mode_req",
		.data		= hb_perf_mode_req,
		.maxlen		= sizeof(hb_perf_mode_req),
		.mode		= 0666,
		.proc_handler	= proc_dostring,
	},
};

int hmbird_pad2p_init(void)
{
	INIT_DELAYED_WORK(&hb_boot_start_work, hb_boot_start_work_fn);
	INIT_DEFERRABLE_WORK(&hb_auto_work, hb_auto_work_fn);
	INIT_WORK(&hb_restore_masks_work, hb_restore_masks_work_fn);
	register_trace_android_vh_scx_enabled(hb_scx_change, NULL);
	register_trace_android_vh_scx_ops_enable_state(hb_scx_state_change, NULL);
	register_trace_android_vh_scx_task_switch_finish(hb_scx_task_switch_finish, NULL);
	register_trace_android_vh_scx_set_cpus_allowed(hb_scx_set_cpus_allowed, NULL);
	register_trace_android_vh_switching_to_scx(hb_switching_to_scx, NULL);
	register_trace_android_vh_sca_migrate_same(hb_sca_migrate_same, NULL);
	register_trace_android_vh_dup_task_struct(hb_mask_dup_task, NULL);
	register_trace_android_vh_free_task(hb_mask_free_task, NULL);
	hb_pad2p_ii_hdr = register_sysctl("hmbird_II", hb_pad2p_ii_table);
	queue_delayed_work(system_unbound_wq, &hb_boot_start_work, 5 * HZ);
	if (hb_auto_attach)
		queue_delayed_work(system_unbound_wq, &hb_auto_work, 12 * HZ);
	return 0;
}

void hmbird_pad2p_exit(void)
{
	if (hb_pad2p_ii_hdr) {
		unregister_sysctl_table(hb_pad2p_ii_hdr);
		hb_pad2p_ii_hdr = NULL;
	}
	unregister_trace_android_vh_free_task(hb_mask_free_task, NULL);
	unregister_trace_android_vh_dup_task_struct(hb_mask_dup_task, NULL);
	unregister_trace_android_vh_sca_migrate_same(hb_sca_migrate_same, NULL);
	unregister_trace_android_vh_switching_to_scx(hb_switching_to_scx, NULL);
	unregister_trace_android_vh_scx_set_cpus_allowed(hb_scx_set_cpus_allowed, NULL);
	unregister_trace_android_vh_scx_task_switch_finish(hb_scx_task_switch_finish, NULL);
	unregister_trace_android_vh_scx_ops_enable_state(hb_scx_state_change, NULL);
	unregister_trace_android_vh_scx_enabled(hb_scx_change, NULL);
	tracepoint_synchronize_unregister();
	cancel_delayed_work_sync(&hb_boot_start_work);
	cancel_delayed_work_sync(&hb_auto_work);
	hb_mask_session_stop(true);
	flush_work(&hb_restore_masks_work);
}
