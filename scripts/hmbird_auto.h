/* SPDX-License-Identifier: GPL-2.0-only */
/* OPD2413 game attach policy, included by hmbird_op16_compat.c. */
#include <linux/delay.h>
#include <linux/rhashtable.h>
#include <linux/sched/task.h>
#include <kernel/sched/ext_internal.h>

extern struct scx_sched __rcu *scx_root;
extern struct sched_class *addr_ext_sched_class;
extern void get_scx_state(int *enabled, int *state);

#define HB_ATTACH_RETRY_MAX 8

static atomic_t hb_lost = ATOMIC_INIT(0);
static pid_t hb_blocked_pid;
static pid_t hb_owner_pid;
static pid_t hb_retry_pid;
static unsigned int hb_attach_retries;
static unsigned int hb_mismatches;

/*
 * ColorOS 16 libhmbird_v2.so puts nr_cpus_allowed > 1 tasks into global or
 * per-cluster DSQs. Reserved/exclusive CPUs never consume global DSQs, so a
 * multi-CPU user thread pinned solely to reserved/exclusive CPUs (e.g.
 * gameopt-service ControlLooper on CPUs 6-7 with cpus_reserved=0xf0) stalls
 * until the sched_ext watchdog kills hmbird_II.
 *
 * Temporarily widen only such trapped user tasks to task_cpu_possible_mask(p)
 * while HMBird is active, and restore their saved masks asynchronously via
 * set_cpus_allowed_ptr() after SCX_DISABLED so migrate_disable() invariants
 * on 6.18 are preserved.
 */
#define HB_SAVED_MASK_MAX 128
#define HB_PIPE_MAX 6

struct hb_saved_mask {
	struct task_struct *task;
	cpumask_t mask;
	u64 gen;
};

struct hb_pipe_state {
	pid_t tid;
	int cpu;
	bool widened;
	cpumask_t saved_mask;
};

static DEFINE_RAW_SPINLOCK(hb_mask_lock);
static struct hb_saved_mask hb_saved_masks[HB_SAVED_MASK_MAX];
static unsigned int hb_saved_mask_cnt;
static struct hb_pipe_pair hb_pipe_guard[HB_PIPE_MAX];
static int hb_pipe_guard_cnt;
static struct hb_pipe_state hb_pipe_cur[HB_PIPE_MAX];
static int hb_pipe_cur_cnt;
static cpumask_t hb_normal_cpus;
static bool hb_mask_active;
static u64 hb_mask_gen;
static struct work_struct hb_restore_masks_work;

static bool hb_mask_task_eligible(struct task_struct *p)
{
	if (!p || (p->flags & (PF_KTHREAD | PF_NO_SETAFFINITY)))
		return false;
	if (READ_ONCE(p->exit_state) || !refcount_read(&p->usage))
		return false;
	return true;
}

static bool hb_pipe_blocks_target_locked(struct task_struct *p,
					 const struct cpumask *mask)
{
	int i;

	if (!p || !hb_pipe_guard_cnt || cpumask_weight(mask) <= 1)
		return false;
	for (i = 0; i < hb_pipe_guard_cnt; i++) {
		if (hb_pipe_guard[i].tid == p->pid)
			return !cpumask_test_cpu(hb_pipe_guard[i].cpu, mask);
	}
	return false;
}

static bool hb_mask_needs_widen_locked(struct task_struct *p,
				       const struct cpumask *mask)
{
	if (!hb_mask_active || cpumask_empty(&hb_normal_cpus))
		return false;
	if (hb_pipe_blocks_target_locked(p, mask))
		return true;
	return cpumask_weight(mask) > 1 &&
	       !cpumask_intersects(mask, &hb_normal_cpus);
}

static int hb_saved_mask_find_locked(struct task_struct *p)
{
	unsigned int i;

	for (i = 0; i < hb_saved_mask_cnt; i++) {
		if (hb_saved_masks[i].task == p)
			return (int)i;
	}
	return -1;
}

static void hb_saved_mask_del_at_locked(unsigned int idx)
{
	hb_saved_mask_cnt--;
	if (idx < hb_saved_mask_cnt)
		hb_saved_masks[idx] = hb_saved_masks[hb_saved_mask_cnt];
	hb_saved_masks[hb_saved_mask_cnt].task = NULL;
}

static bool hb_saved_mask_put_locked(struct task_struct *p,
				     const struct cpumask *mask)
{
	int idx = hb_saved_mask_find_locked(p);

	if (idx >= 0) {
		cpumask_copy(&hb_saved_masks[idx].mask, mask);
		hb_saved_masks[idx].gen = hb_mask_gen;
		return true;
	}
	if (hb_saved_mask_cnt >= HB_SAVED_MASK_MAX) {
		pr_warn_once("hmbird_op16: saved cpumask table full (%u)\n",
			     HB_SAVED_MASK_MAX);
		return false;
	}
	hb_saved_masks[hb_saved_mask_cnt].task = p;
	cpumask_copy(&hb_saved_masks[hb_saved_mask_cnt].mask, mask);
	hb_saved_masks[hb_saved_mask_cnt].gen = hb_mask_gen;
	hb_saved_mask_cnt++;
	return true;
}

static bool hb_is_hmbird_ops(void)
{
	struct scx_sched *sch;
	bool match;

	rcu_read_lock();
	sch = rcu_dereference(scx_root);
	match = sch && (!strcmp(sch->ops.name, "hmbird_II") ||
			!strcmp(sch->ops.name, "CameraScene") ||
			!strcmp(sch->ops.name, "multimedia"));
	rcu_read_unlock();
	return match;
}

static void hb_mask_session_start(void)
{
	cpumask_t excl, resv, blocked, normal;
	unsigned long flags;

	if (!hb_is_hmbird_ops())
		return;

	cpumask_clear(&excl);
	cpumask_clear(&resv);
	cfg_cpus_get(&excl, &resv);
	cpumask_or(&blocked, &excl, &resv);
	cpumask_andnot(&normal, cpu_online_mask, &blocked);

	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	hb_mask_gen++;
	cpumask_copy(&hb_normal_cpus, &normal);
	WRITE_ONCE(hb_mask_active, !cpumask_empty(&normal));
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);
}

static void hb_mask_session_stop(bool queue_restore)
{
	unsigned long flags;
	bool has_saved;

	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	WRITE_ONCE(hb_mask_active, false);
	has_saved = hb_saved_mask_cnt > 0;
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);

	if (queue_restore && has_saved)
		queue_work(system_unbound_wq, &hb_restore_masks_work);
}

static void hb_widen_task_mask(struct task_struct *p)
{
	const struct cpumask *possible;
	unsigned long flags;
	bool widen = false;
	int idx;

	if (!READ_ONCE(hb_mask_active) || !hb_mask_task_eligible(p))
		return;
	if (p->migration_pending)
		return;

	possible = task_cpu_possible_mask(p);
	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	if (hb_mask_active) {
		idx = hb_saved_mask_find_locked(p);
		if (idx >= 0) {
			if (hb_mask_needs_widen_locked(p, &hb_saved_masks[idx].mask)) {
				hb_saved_masks[idx].gen = hb_mask_gen;
				widen = !cpumask_equal(&p->cpus_mask, possible);
			}
		} else if (hb_mask_needs_widen_locked(p, &p->cpus_mask)) {
			widen = hb_saved_mask_put_locked(p, &p->cpus_mask);
		}
	}
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);

	if (widen) {
		cpumask_copy(&p->cpus_mask, possible);
		p->nr_cpus_allowed = cpumask_weight(&p->cpus_mask);
	}
}

static void hb_scx_task_switch_finish(void *unused, struct task_struct *p,
				      int enable)
{
	if (!enable || !p)
		return;
	if (addr_ext_sched_class && p->sched_class != addr_ext_sched_class)
		return;
	hb_widen_task_mask(p);
}

static void hb_switching_to_scx(void *unused, struct rq *rq,
				struct task_struct *p)
{
	hb_widen_task_mask(p);
}

static void hb_scx_set_cpus_allowed(void *unused, struct task_struct *p,
				    struct affinity_context *ac, int *done)
{
	const struct cpumask *possible;
	unsigned long flags;
	bool widen = false;
	int idx;

	if (!p || !ac || (ac->flags & (SCA_MIGRATE_ENABLE | SCA_MIGRATE_DISABLE)))
		return;
	if (!READ_ONCE(hb_mask_active) || !hb_mask_task_eligible(p))
		return;

	possible = task_cpu_possible_mask(p);
	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	if (hb_mask_active && hb_mask_needs_widen_locked(p, ac->new_mask)) {
		widen = hb_saved_mask_put_locked(p, ac->new_mask);
	} else {
		idx = hb_saved_mask_find_locked(p);
		if (idx >= 0)
			hb_saved_mask_del_at_locked((unsigned int)idx);
	}
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);

	if (!widen)
		return;

	cpumask_copy(&p->cpus_mask, possible);
	p->nr_cpus_allowed = cpumask_weight(&p->cpus_mask);
	if (ac->flags & SCA_USER)
		swap(p->user_cpus_ptr, ac->user_mask);
	*done = 1;
}

static void hb_sca_migrate_same(void *unused, struct task_struct *p,
				struct affinity_context *ac)
{
	unsigned long flags;
	int idx;

	if (!p || !ac || (ac->flags & (SCA_MIGRATE_ENABLE | SCA_MIGRATE_DISABLE)))
		return;
	if (!READ_ONCE(hb_saved_mask_cnt))
		return;

	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	idx = hb_saved_mask_find_locked(p);
	if (idx >= 0 && !hb_mask_needs_widen_locked(p, ac->new_mask))
		hb_saved_mask_del_at_locked((unsigned int)idx);
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);
}

static void hb_mask_dup_task(void *unused, struct task_struct *tsk,
			     struct task_struct *orig)
{
	unsigned long flags;
	cpumask_t saved;
	int idx;

	/* Do not clear scx_entity_pool here: dup_task_struct runs before alloc_pid(),
	 * so tsk->pid == orig->pid and clearing by PID would wipe the parent's sched_prop. */
	if (!tsk || !orig || !READ_ONCE(hb_saved_mask_cnt))
		return;
	if (tsk->flags & (PF_KTHREAD | PF_NO_SETAFFINITY))
		return;

	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	idx = hb_saved_mask_find_locked(orig);
	if (idx >= 0 && hb_mask_active) {
		cpumask_copy(&saved, &hb_saved_masks[idx].mask);
		hb_saved_mask_put_locked(tsk, &saved);
	}
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);
}

static void hb_mask_free_task(void *unused, struct task_struct *p)
{
	unsigned long flags;
	int idx;

	if (p)
		hb_clear_task_sched_prop(p);
	if (!p || !READ_ONCE(hb_saved_mask_cnt))
		return;

	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	idx = hb_saved_mask_find_locked(p);
	if (idx >= 0)
		hb_saved_mask_del_at_locked((unsigned int)idx);
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);
}

static void hb_restore_masks_work_fn(struct work_struct *work)
{
	unsigned int restored = 0;

	for (;;) {
		struct task_struct *p = NULL;
		cpumask_t saved;
		unsigned long flags;
		unsigned int i;
		bool alive = false;

		raw_spin_lock_irqsave(&hb_mask_lock, flags);
		for (i = 0; i < hb_saved_mask_cnt; i++) {
			if (hb_mask_active && hb_saved_masks[i].gen == hb_mask_gen)
				continue;
			p = hb_saved_masks[i].task;
			cpumask_copy(&saved, &hb_saved_masks[i].mask);
			alive = !!tryget_task_struct(p);
			hb_saved_mask_del_at_locked(i);
			break;
		}
		raw_spin_unlock_irqrestore(&hb_mask_lock, flags);

		if (!p)
			break;
		if (alive) {
			if (!READ_ONCE(p->exit_state)) {
				set_cpus_allowed_ptr(p, &saved);
				restored++;
			}
			put_task_struct(p);
		}
	}

	if (restored)
		pr_info("hmbird_op16: restored cpumask for %u task(s)\n", restored);
}

static void hb_scx_state_change(void *unused, int state)
{
	if (state == SCX_DISABLED)
		hb_mask_session_stop(true);
}

/* Only relax the plugin veto. The core still checks task affinity, CPU
 * availability and migration constraints before moving a remote task.
 */
static bool hb_waited_too_long(unsigned long runnable_at)
{
	return (READ_ONCE(hb_auto_attached) || READ_ONCE(hb_mask_active)) &&
		time_after_eq(jiffies, runnable_at + msecs_to_jiffies(100));
}

static bool hb_scx_ready(void)
{
	struct scx_sched *sch;
	int enabled, state;
	bool ready;

	rcu_read_lock();
	sch = rcu_dereference(scx_root);
	get_scx_state(&enabled, &state);
	ready = enabled && state == SCX_ENABLED && sch &&
		atomic_read(&sch->exit_kind) == SCX_EXIT_NONE &&
		!strcmp(sch->ops.name, "hmbird_II");
	rcu_read_unlock();
	return ready && !atomic_read(&hb_lost);
}

/* Never do file or socket I/O in a scheduler callback. */
static void hb_scx_change(void *unused, int enabled)
{
	if (enabled) {
		hb_mask_session_start();
		return;
	}
	hb_mask_session_stop(false);
	if (READ_ONCE(hb_auto_attached)) {
		atomic_set(&hb_lost, 1);
		mod_delayed_work(system_unbound_wq, &hb_auto_work, 0);
	}
}

static bool hb_governor_is(struct cpufreq_policy *pol, const char *name)
{
	bool match;

	down_read(&pol->rwsem);
	match = pol->governor && !strcmp(pol->governor->name, name);
	up_read(&pol->rwsem);
	return match;
}

/* Verify both clusters. On rollback leave other user-selected governors alone. */
static bool hb_governors(bool attach, bool check_only)
{
	const char *gov = attach ? "hmbird" : "walt";
	unsigned int cpu, seen = 0;
	bool ok = true;

	for_each_online_cpu(cpu) {
		struct cpufreq_policy *pol = cpufreq_cpu_get(cpu);
		char path[96];
		struct file *f;
		loff_t pos = 0;
		ssize_t n;

		if (!pol) {
			ok = false;
			continue;
		}
		if (READ_ONCE(pol->cpu) != cpu)
			goto put;
		seen++;
		if (hb_governor_is(pol, gov))
			goto put;
		if (check_only) {
			ok = false;
			goto put;
		}
		if (!attach && !hb_governor_is(pol, "hmbird"))
			goto put;
		scnprintf(path, sizeof(path),
			  "/sys/devices/system/cpu/cpufreq/%s/scaling_governor",
			  kobject_name(&pol->kobj));
		f = filp_open(path, O_WRONLY, 0);
		if (IS_ERR(f)) {
			n = PTR_ERR(f);
		} else {
			n = kernel_write(f, gov, strlen(gov), &pos);
			filp_close(f, NULL);
		}
		if (n != (ssize_t)strlen(gov) || !hb_governor_is(pol, gov)) {
			pr_warn_ratelimited("hmbird_op16: CPU%u failed to select %s (%zd)\n",
					    cpu, gov, n);
			ok = false;
		}
put:
		cpufreq_cpu_put(pol);
	}
	return seen && ok;
}

/* Apply official SM8750 hmbird governor defaults when auto-attach owns the session. */
static void hb_tune_governors(void)
{
	unsigned int cpu;

	for_each_online_cpu(cpu) {
		struct cpufreq_policy *pol = cpufreq_cpu_get(cpu);
		char path[112];

		if (!pol)
			continue;
		if (READ_ONCE(pol->cpu) != cpu || !hb_governor_is(pol, "hmbird"))
			goto put;
		scnprintf(path, sizeof(path),
			  "/sys/devices/system/cpu/cpufreq/%s/hmbird/mul_tl",
			  kobject_name(&pol->kobj));
		hb_write_sysfs_str(path, "0");
		scnprintf(path, sizeof(path),
			  "/sys/devices/system/cpu/cpufreq/%s/hmbird/target_loads",
			  kobject_name(&pol->kobj));
		hb_write_sysfs_str(path, cpu == 0 ? "80" : "76");
		scnprintf(path, sizeof(path),
			  "/sys/devices/system/cpu/cpufreq/%s/hmbird/apply_freq_immediately",
			  kobject_name(&pol->kobj));
		hb_write_sysfs_str(path, "1");
put:
		cpufreq_cpu_put(pol);
	}
}

static void hb_pipe_publish_guard(const struct hb_pipe_state *arr, int cnt)
{
	unsigned long flags;
	int i;

	raw_spin_lock_irqsave(&hb_mask_lock, flags);
	hb_pipe_guard_cnt = cnt;
	for (i = 0; i < cnt; i++) {
		hb_pipe_guard[i].tid = arr[i].tid;
		hb_pipe_guard[i].cpu = arr[i].cpu;
	}
	raw_spin_unlock_irqrestore(&hb_mask_lock, flags);
}

static void hb_pipe_clear(pid_t game_pid)
{
	int i;

	hb_pipe_publish_guard(NULL, 0);
	for (i = 0; i < hb_pipe_cur_cnt; i++) {
		struct task_struct *t;

		if (game_pid <= 0)
			continue;
		t = hb_lookup_game_task(hb_pipe_cur[i].tid, game_pid);
		if (!t)
			continue;
		hmbird_sched_prop_set_prefer_cpu(t, 0, false);
		if (hb_pipe_cur[i].widened)
			set_cpus_allowed_ptr(t, &hb_pipe_cur[i].saved_mask);
		put_task_struct(t);
	}
	hb_pipe_cur_cnt = 0;
}

/* Bridge official COSA/gameopt pipeline_pids_cpus into hmbird_II prefer_cpu,
 * relaxing conflicting bind_list masks (e.g. stock 6.6 Thread- on 0-5) for the session. */
static void hb_pipe_sync(pid_t game_pid)
{
	struct hb_pipe_pair raw[HB_PIPE_MAX];
	struct hb_pipe_state next[HB_PIPE_MAX];
	int raw_cnt, next_cnt = 0;
	int i, j;
	bool changed = false;

	if (!hb_auto_attached || game_pid <= 0)
		return;

	raw_cnt = hb_read_pipeline(raw, HB_PIPE_MAX);
	for (i = 0; i < raw_cnt && next_cnt < HB_PIPE_MAX; i++) {
		if (raw[i].tid <= 0 || raw[i].cpu < 0 || raw[i].cpu >= 8)
			continue;
		if (!cpumask_test_cpu(raw[i].cpu, cpu_online_mask))
			continue;
		next[next_cnt].tid = raw[i].tid;
		next[next_cnt].cpu = raw[i].cpu;
		next[next_cnt].widened = false;
		cpumask_clear(&next[next_cnt].saved_mask);
		for (j = 0; j < hb_pipe_cur_cnt; j++) {
			if (hb_pipe_cur[j].tid == raw[i].tid) {
				next[next_cnt].widened = hb_pipe_cur[j].widened;
				cpumask_copy(&next[next_cnt].saved_mask,
					     &hb_pipe_cur[j].saved_mask);
				break;
			}
		}
		next_cnt++;
	}

	if (next_cnt != hb_pipe_cur_cnt) {
		changed = true;
	} else {
		for (i = 0; i < next_cnt; i++) {
			if (next[i].tid != hb_pipe_cur[i].tid ||
			    next[i].cpu != hb_pipe_cur[i].cpu) {
				changed = true;
				break;
			}
		}
	}

	/* Publish updated guard first so removed TIDs can be restored cleanly. */
	hb_pipe_publish_guard(next, next_cnt);

	for (i = 0; i < hb_pipe_cur_cnt; i++) {
		bool keep = false;

		for (j = 0; j < next_cnt; j++) {
			if (next[j].tid == hb_pipe_cur[i].tid) {
				keep = true;
				break;
			}
		}
		if (!keep) {
			struct task_struct *t = hb_lookup_game_task(hb_pipe_cur[i].tid, game_pid);
			if (t) {
				hmbird_sched_prop_set_prefer_cpu(t, 0, false);
				if (hb_pipe_cur[i].widened)
					set_cpus_allowed_ptr(t, &hb_pipe_cur[i].saved_mask);
				put_task_struct(t);
			}
		}
	}

	for (i = 0; i < next_cnt; i++) {
		struct task_struct *t = hb_lookup_game_task(next[i].tid, game_pid);
		const struct cpumask *possible;

		if (!t)
			continue;
		hmbird_sched_prop_set_prefer_cpu(t, 1U << next[i].cpu, true);
		possible = task_cpu_possible_mask(t);
		if (!cpumask_test_cpu(next[i].cpu, &t->cpus_mask) &&
		    hb_mask_task_eligible(t) &&
		    cpumask_weight(&t->cpus_mask) > 1 &&
		    cpumask_test_cpu(next[i].cpu, possible)) {
			if (!next[i].widened) {
				cpumask_copy(&next[i].saved_mask, &t->cpus_mask);
				next[i].widened = true;
			}
			set_cpus_allowed_ptr(t, possible);
		}
		put_task_struct(t);
	}

	for (i = 0; i < next_cnt; i++)
		hb_pipe_cur[i] = next[i];
	hb_pipe_cur_cnt = next_cnt;

	if (changed && next_cnt)
		pr_info("hmbird_op16: bridged %d pipeline thread(s) for pid=%d\n",
			next_cnt, game_pid);
}

/* Serialize game transitions and sysctl writes. An unexpected exit is final
 * for this game process, even when the ColorOS manager still returns success.
 */
static void hb_stop_game(bool failed)
{
	int ret, i;
	bool owned = hb_auto_attached;

	hb_pipe_clear(hb_owner_pid);
	WRITE_ONCE(hb_auto_attached, false);
	if (failed)
		hb_blocked_pid = hb_owner_pid;
	if (owned) {
		for (i = 0; i < 3; i++) {
			if (hb_governors(false, false))
				break;
			msleep(20);
		}
		if (i == 3)
			pr_warn("hmbird_op16: incomplete governor rollback\n");
	}
	/* Clear a stale manager scene even if the watchdog already removed SCX. */
	ret = hb_socket_cmd(HB_CMD_DETACH, hb_attached_pkg);
	if (ret)
		pr_warn("hmbird_op16: manager detach failed (%d)\n", ret);
	pr_info("hmbird_op16: %s pid=%d\n",
		failed ? "fallback, blocked" : "detached", hb_owner_pid);
	hb_owner_pid = 0;
	hb_mismatches = 0;
}

static bool hb_is_transient_connect_err(int err)
{
	return err == -ECONNREFUSED || err == -ENOENT || err == -EAGAIN;
}

static void hb_start_game(pid_t pid, const char *pkg)
{
	int ret, i;

	if (hb_retry_pid != pid) {
		hb_retry_pid = pid;
		hb_attach_retries = 0;
	}

	atomic_set(&hb_lost, 0);
	ret = hb_socket_cmd(HB_CMD_ATTACH, pkg);
	if (ret) {
		if (hb_is_transient_connect_err(ret) &&
		    ++hb_attach_retries <= HB_ATTACH_RETRY_MAX) {
			pr_info("hmbird_op16: attach transient error pid=%d (%d), retry %u/%u\n",
				pid, ret, hb_attach_retries, HB_ATTACH_RETRY_MAX);
			return;
		}
		hb_blocked_pid = pid;
		hb_retry_pid = 0;
		hb_attach_retries = 0;
		pr_warn("hmbird_op16: attach failed pid=%d (%d)\n", pid, ret);
		return;
	}
	hb_retry_pid = 0;
	hb_attach_retries = 0;

	hb_owner_pid = pid;
	strscpy(hb_attached_pkg, pkg, sizeof(hb_attached_pkg));
	/* A socket ACK can precede SCX_ENABLED, or survive a watchdog exit. */
	for (i = 0; i < 50 && !hb_scx_ready(); i++)
		msleep(20);
	if (!hb_scx_ready()) {
		pr_warn("hmbird_op16: manager ACK without active hmbird_II\n");
		hb_stop_game(true);
		return;
	}
	WRITE_ONCE(hb_auto_attached, true);
	if (!hb_scx_ready() || !hb_governors(true, false) || !hb_scx_ready()) {
		hb_stop_game(true);
		return;
	}
	hb_tune_governors();
	hb_pipe_sync(pid);
	pr_info("hmbird_op16: confirmed hmbird_II for %s (pid=%d, widened=%u, pipe=%d)\n",
		pkg, pid, READ_ONCE(hb_saved_mask_cnt), hb_pipe_cur_cnt);
}

static void hb_auto_work_fn(struct work_struct *work)
{
	char pkg[40] = { 0 };
	pid_t pid = 0;

	mutex_lock(&hb_auto_lock);
	if (hb_auto_attach == 2) {
		pid = -1; /* Force mode has its own session. */
		strscpy(pkg, "kernel.force", sizeof(pkg));
	} else if (hb_auto_attach == 1) {
		pid = hb_read_game_pid(pkg, sizeof(pkg));
	}

	if (hb_auto_attached) {
		if (!hb_scx_ready())
			hb_stop_game(hb_auto_attach != 0);
		else if (pid != hb_owner_pid)
			hb_stop_game(false);
		else if (hb_governors(true, true)) {
			hb_mismatches = 0;
			hb_pipe_sync(hb_owner_pid);
		} else if (++hb_mismatches >= 2)
			hb_stop_game(true);
	} else if (pid && pid != hb_blocked_pid && !scx_enabled()) {
		if (hmbird_get_manager_pid() > 0)
			hb_start_game(pid, pkg);
		else
			hb_setprop_ctl_start_manager();
	} else if (!pid) {
		hb_retry_pid = 0;
		hb_attach_retries = 0;
	}

	if (hb_auto_attach)
		queue_delayed_work(system_unbound_wq, &hb_auto_work, msecs_to_jiffies(1500));
	mutex_unlock(&hb_auto_lock);
}

static int hb_auto_attach_handler(const struct ctl_table *table, int write,
				  void *buffer, size_t *lenp, loff_t *ppos)
{
	int ret;

	mutex_lock(&hb_auto_lock);
	ret = proc_douintvec_minmax(table, write, buffer, lenp, ppos);
	if (!ret && write) {
		if (!hb_auto_attach) {
			hb_blocked_pid = 0;
			hb_retry_pid = 0;
			hb_attach_retries = 0;
		}
		mod_delayed_work(system_unbound_wq, &hb_auto_work, 0);
	}
	mutex_unlock(&hb_auto_lock);
	return ret;
}
