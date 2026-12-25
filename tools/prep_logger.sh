#!/bin/bash
# prep_logger.sh <kernel src>: 可选的 bring-up 阶段日志器（仅 OP13_LOGGER=1 时启用）。
# 新增功能：
#   1. op13_ramoops=<size>@<addr> 早期 memblock 内存预留
#   2. ramoops.console_pin=<bytes> 固定保留启动初期环形缓冲头部
#   3. op13_bpf_report 将失败的 BPF_PROG_LOAD 验证器日志转储至 dmesg/pstore
#   4. op13_deadline=<seconds> zygote 超时未启动时转储错误日志、阻塞任务与各 CPU 调用栈
#   5. op13_hold_reboot=1 拦截 kernel_restart()，便于长按电源键+音量上保留 ramoops 日志
set -e
C=${1:?usage: prep_logger.sh <kernel src>}

# 1. op13_ramoops=<size>@<address> 早期 memblock 内存预留
RO=$C/fs/pstore/ram.c
if ! grep -q 'op13_ramoops' "$RO"; then
	perl -0pi -e 's|(#include <linux/module.h>\n)|$1#include <linux/memblock.h>\n|' "$RO"
	cat >> "$RO" <<'EOF'

/* op13: see tools/prep_logger.sh */
static int __init op13_ramoops_reserve(char *s)
{
	phys_addr_t size, base;

	if (!s)
		return -EINVAL;
	size = memparse(s, &s);
	if (*s != '@' || !size)
		return -EINVAL;
	base = memparse(s + 1, &s);
	if (memblock_is_region_reserved(base, size))
		pr_warn("op13_ramoops: %pa+%pa is reserved already\n", &base, &size);
	return memblock_reserve(base, size);
}
early_param("op13_ramoops", op13_ramoops_reserve);
EOF
	grep -q '#include <linux/memblock.h>' "$RO" && grep -q 'early_param("op13_ramoops"' "$RO" \
		|| { echo "ramoops reservation: edit failed"; exit 1; }
	echo "logger: op13_ramoops= reservation added"
fi

# 2. ramoops.console_pin=<bytes> 固定保留控制台日志开头区域
RC=$C/fs/pstore/ram_core.c
RI=$C/fs/pstore/ram_internal.h
if ! grep -q 'op13: pinned start' "$RC"; then
	python3 -I - "$RC" "$RI" "$RO" <<'PY'
import sys
rc, ri, ro = sys.argv[1:4]
def edit(path, old, new, n=1):
	t = open(path).read()
	assert t.count(old) == n, (path, old, t.count(old))
	open(path, "w").write(t.replace(old, new))
edit(ri, "\tchar *old_log;\n\tsize_t old_log_size;\n};",
     "\tchar *old_log;\n\tsize_t old_log_size;\n\tsize_t pin;\t/* op13: pinned start (tools/prep_logger.sh) */\n};")
edit(rc, "\twhile (unlikely(new >= prz->buffer_size))\n\t\tnew -= prz->buffer_size;\n\tatomic_set(&prz->buffer->start, new);",
     "\twhile (unlikely(new >= prz->buffer_size))\n\t\tnew -= prz->buffer_size - prz->pin;\t/* op13: pinned start */\n"
     "\tatomic_set(&prz->buffer->start, new);")
edit(rc, "\tif (unlikely(c > prz->buffer_size)) {\n\t\ts += c - prz->buffer_size;\n\t\tc = prz->buffer_size;\n\t}\n\n\tbuffer_size_add(prz, c);",
     "\tif (unlikely(c > prz->buffer_size - prz->pin)) {\n\t\ts += c - (prz->buffer_size - prz->pin);\n"
     "\t\tc = prz->buffer_size - prz->pin;\n\t}\n\n\tbuffer_size_add(prz, c);", 2)
edit(rc, "\t\ts += rem;\n\t\tc -= rem;\n\t\tstart = 0;\n\t}\n\tpersistent_ram_update(prz, s, start, c);\n\n\tpersistent_ram_update_header_ecc(prz);",
     "\t\ts += rem;\n\t\tc -= rem;\n\t\tstart = prz->pin;\n\t}\n\tpersistent_ram_update(prz, s, start, c);\n\n\tpersistent_ram_update_header_ecc(prz);")
edit(rc, "\t\ts += rem;\n\t\tc -= rem;\n\t\tstart = 0;\n\t}\n\tif (likely(!ret))",
     "\t\ts += rem;\n\t\tc -= rem;\n\t\tstart = prz->pin;\n\t}\n\tif (likely(!ret))")
edit(ro, "MODULE_PARM_DESC(console_size, \"size of kernel console log\");\n",
     "MODULE_PARM_DESC(console_size, \"size of kernel console log\");\n\n"
     "/* op13: see tools/prep_logger.sh */\nstatic ulong op13_console_pin;\n"
     "module_param_named(console_pin, op13_console_pin, ulong, 0400);\n"
     "MODULE_PARM_DESC(console_pin, \"bytes at the console zone's start a full ring does not overwrite\");\n")
edit(ro, "\terr = ramoops_init_prz(\"console\", dev, cxt, &cxt->cprz, &paddr,\n\t\t\t       cxt->console_size, 0);\n\tif (err)\n\t\tgoto fail_init;\n",
     "\terr = ramoops_init_prz(\"console\", dev, cxt, &cxt->cprz, &paddr,\n\t\t\t       cxt->console_size, 0);\n\tif (err)\n\t\tgoto fail_init;\n"
     "\tif (cxt->cprz && op13_console_pin &&\n"
     "\t    op13_console_pin + 4096 <= cxt->cprz->buffer_size) {\t/* op13: pinned start */\n"
     "\t\tcxt->cprz->pin = op13_console_pin;\n"
     "\t\tpr_info(\"op13: console zone: first %lu bytes kept\\n\", op13_console_pin);\n\t}\n")
PY
	grep -q 'op13: pinned start' "$RC" && grep -q 'size_t pin;' "$RI" && grep -q 'console_pin' "$RO" \
		|| { echo "pstore pinned start: edit failed"; exit 1; }
	echo "logger: ramoops.console_pin= added"
fi

# 3. 将失败的 BPF 程序加载信息输出到内核日志
BS=$C/kernel/bpf/syscall.c
if ! grep -q 'op13: failed program loads' "$BS"; then
	python3 -I - "$BS" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old_case = "\tcase BPF_PROG_LOAD:\n\t\terr = bpf_prog_load(&attr, uattr, size);\n\t\tbreak;\n"
old_fn = "static int __sys_bpf(enum bpf_cmd cmd, bpfptr_t uattr, unsigned int size)\n"
assert t.count(old_case) == 1 and t.count(old_fn) == 1, "bpf report: anchors"
fn = r'''/* op13: failed program loads, in the kernel log (tools/prep_logger.sh) */
static void op13_bpf_report(const union bpf_attr *attr, bpfptr_t uattr, int err)
{
	static atomic_t n_reported = ATOMIC_INIT(0);
	const u32 chunk = 2048;
	u32 size = attr->log_size, off = 0, keep = 0, len;
	char *buf, *p, *line;

	pr_err("bpf: program '%.16s' (type %u, attach %u, %u insns) did not load: %d\n",
		attr->prog_name, attr->prog_type, attr->expected_attach_type, attr->insn_cnt, err);
	if (atomic_inc_return(&n_reported) > 16 || uattr.is_kernel || !attr->log_buf ||
	    !attr->log_level || size < 2)
		return;
	buf = kmalloc(2 * chunk + 1, GFP_KERNEL);
	if (!buf)
		return;
	while (off < size) {
		u32 n = min(chunk, size - off);

		if (keep == 2 * chunk) {
			memmove(buf, buf + chunk, chunk);
			keep = chunk;
		}
		if (copy_from_user(buf + keep, u64_to_user_ptr(attr->log_buf + off), n))
			break;
		len = strnlen(buf + keep, n);
		keep += len;
		if (len < n)
			break;
		off += n;
	}
	buf[keep] = 0;
	p = keep > 1536 ? strchrnul(buf + keep - 1536, '\n') : buf;
	if (!keep)
		pr_err("bpf:   (the verifier said nothing)\n");
	while ((line = strsep(&p, "\n")) != NULL)
		if (*line)
			pr_err("bpf:   %s\n", line);
	kfree(buf);
}

'''
t = t.replace(old_fn, fn + old_fn)
old_sc = "SYSCALL_DEFINE3(bpf, int, cmd, union bpf_attr __user *, uattr, unsigned int, size)\n{\n\treturn __sys_bpf(cmd, USER_BPFPTR(uattr), size);\n}\n"
assert t.count(old_sc) == 1, "bpf report: syscall anchor"
t = t.replace(old_sc, """SYSCALL_DEFINE3(bpf, int, cmd, union bpf_attr __user *, uattr, unsigned int, size)
{
	int ret = __sys_bpf(cmd, USER_BPFPTR(uattr), size);

	/* op13: the BPF loaders' failing calls, whatever the command (tools/prep_logger.sh) */
	if (ret < 0 && (strstr(current->comm, "BpfLoad") || strstr(current->comm, "bpfload"))) {
		static atomic_t n_calls = ATOMIC_INIT(0);

		if (atomic_inc_return(&n_calls) <= 64)
			pr_err("bpf: %s[%d]: bpf(cmd %d, size %u) = %d\\n", current->comm,
			       task_pid_nr(current), cmd, size, ret);
	}
	return ret;
}
""")
t = t.replace(old_case, "\tcase BPF_PROG_LOAD:\n\t\terr = bpf_prog_load(&attr, uattr, size);\n"
              "\t\tif (err < 0)\n\t\t\top13_bpf_report(&attr, uattr, err);\t/* op13: failed program loads */\n"
              "\t\tbreak;\n")
open(p, "w").write(t)
PY
	grep -q 'op13: failed program loads' "$BS" || { echo "bpf load report: edit failed"; exit 1; }
	echo "logger: bpf load report added"
fi

# 4. op13_deadline=<seconds> 启动卡死诊断转储
PA=$C/kernel/panic.c
if ! grep -q 'op13_deadline' "$PA"; then
	cat >> "$PA" <<'EOF'

/* op13: see tools/prep_logger.sh */
#include <linux/sched/signal.h>
#include <linux/sizes.h>
#include <linux/workqueue.h>

static unsigned int op13_deadline;
core_param(op13_deadline, op13_deadline, uint, 0444);

static bool op13_zygote_seen(void)
{
	struct task_struct *p;
	bool seen = false;

	rcu_read_lock();
	for_each_process(p) {
		if (!strncmp(p->comm, "zygote", 6) || !strcmp(p->comm, "system_server")) {
			seen = true;
			break;
		}
	}
	rcu_read_unlock();
	return seen;
}

static void op13_show_boot_tasks(void)
{
	static const char * const names[] = { "init", "modprobe", "insmod", "k618", "ueventd" };
	struct task_struct *g, *t;
	unsigned int i;

	pr_emerg("op13: init and the module loaders:\n");
	rcu_read_lock();
	for_each_process_thread(g, t) {
		for (i = 0; i < ARRAY_SIZE(names); i++) {
			if (!strncmp(t->comm, names[i], strlen(names[i]))) {
				sched_show_task(t);
				break;
			}
		}
	}
	rcu_read_unlock();
}

static void op13_replay_errors(void)
{
	static char line[1024];
	struct kmsg_dump_iter iter;
	unsigned int n = 0, over = 0;
	size_t len, out = 0;
	u64 stop;

	kmsg_dump_rewind(&iter);
	stop = iter.next_seq;
	pr_emerg("op13: this boot's kernel errors so far:\n");
	while (iter.cur_seq < stop && kmsg_dump_get_line(&iter, true, line, sizeof(line) - 1, &len)) {
		unsigned int prio = 0, i = 1;

		line[len] = '\0';
		if (line[0] != '<')
			continue;
		while (line[i] >= '0' && line[i] <= '9')
			prio = prio * 10 + (line[i++] - '0');
		if (prio > 7)
			continue;
		if (prio > 4 || (prio == 4 && !strstr(line, "symbol") && !strstr(line, "probe")
				 && !strstr(line, "fail") && !strstr(line, "error")))
			continue;
		if (strstr(line, "op13") || strstr(line, "blocked for more than"))
			continue;
		if (out + len > SZ_64K) {
			over++;
			continue;
		}
		out += len;
		n++;
		pr_emerg("op13| %s", line + i + 1);
	}
	pr_emerg("op13: %u error lines replayed, %u more past 64 KiB\n", n, over);
}

static unsigned int op13_deadline_runs;

static void op13_deadline_fn(struct work_struct *work)
{
	if (op13_zygote_seen()) {
		pr_emerg("op13: zygote is up, boot deadline off\n");
		return;
	}
	console_verbose();
	pr_emerg("op13: no zygote %u s into the boot: its errors, blocked tasks and CPUs follow\n",
		 op13_deadline + 60 * op13_deadline_runs);
	op13_replay_errors();
	show_state_filter(TASK_UNINTERRUPTIBLE);
	op13_show_boot_tasks();
	trigger_all_cpu_backtrace();
	pr_emerg("op13: boot deadline (%u s) reached: reset with Power+VolUp\n", op13_deadline);
	if (++op13_deadline_runs < 6)
		queue_delayed_work(system_highpri_wq, to_delayed_work(work), 60 * HZ);
}
static DECLARE_DELAYED_WORK(op13_deadline_work, op13_deadline_fn);

static int __init op13_deadline_init(void)
{
	if (op13_deadline)
		queue_delayed_work(system_highpri_wq, &op13_deadline_work, op13_deadline * HZ);
	return 0;
}
late_initcall(op13_deadline_init);
EOF
	grep -q 'late_initcall(op13_deadline_init)' "$PA" || { echo "boot deadline: edit failed"; exit 1; }
	echo "logger: op13_deadline= boot deadline added"
fi

# 5. op13_hold_reboot=1 挂起重启流程，以便长按电源键+音量上保留 ramoops 日志
RB=$C/kernel/reboot.c
if ! grep -q 'op13_hold_reboot' "$RB"; then
	python3 -I - "$RB" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
hold = '''/* op13: see tools/prep_logger.sh */
#include <linux/moduleparam.h>
#include <linux/sched.h>
static bool op13_hold_reboot;
core_param(op13_hold_reboot, op13_hold_reboot, bool, 0644);

static void op13_hold(const char *cmd)
{
	pr_emerg("op13: restart%s%s held (op13_hold_reboot): reset with Power+VolUp\\n",
		 cmd ? " with command " : "", cmd ? cmd : "");
	dump_stack();
	for (;;)
		schedule_timeout_idle(60 * HZ);
}

'''
head = "void kernel_restart(char *cmd)\n{\n"
assert s.count(head) == 1, "kernel_restart"
s = s.replace(head, hold + head + "\tif (op13_hold_reboot)\n\t\top13_hold(cmd);\n", 1)
open(p, "w").write(s)
PY
	grep -q 'op13_hold(cmd);' "$RB" || { echo "hold reboot: edit failed"; exit 1; }
	echo "logger: op13_hold_reboot= added"
fi
