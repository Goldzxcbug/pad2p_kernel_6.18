#!/usr/bin/env python3
"""在模拟 ColorOS、SCX 与 CPU 策略环境下验证平板的游戏挂载与 cpumask 放宽逻辑。"""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
policy = (ROOT / 'scripts/hmbird_auto.h').read_text()
vendor = ROOT / 'out/walt/oplus_bsp_sched_ext'
assert policy == (vendor / 'hmbird_auto.h').read_text()
pad2p = (vendor / 'hmbird_pad2p.c').read_text()
for hook in (
    'register_trace_android_vh_scx_enabled(hb_scx_change, NULL);',
    'register_trace_android_vh_scx_ops_enable_state(hb_scx_state_change, NULL);',
    'register_trace_android_vh_scx_task_switch_finish(hb_scx_task_switch_finish, NULL);',
    'register_trace_android_vh_scx_set_cpus_allowed(hb_scx_set_cpus_allowed, NULL);',
    'register_trace_android_vh_switching_to_scx(hb_switching_to_scx, NULL);',
    'register_trace_android_vh_sca_migrate_same(hb_sca_migrate_same, NULL);',
    'register_trace_android_vh_dup_task_struct(hb_mask_dup_task, NULL);',
    'register_trace_android_vh_free_task(hb_mask_free_task, NULL);',
    '.proc_handler\t= hb_auto_attach_handler,',
    '.procname\t= "perf_mode_req",',
    'queue_delayed_work(system_unbound_wq, &hb_boot_start_work, 5 * HZ);',
    'static unsigned int hb_auto_attach = 1;',
    'queue_delayed_work(system_unbound_wq, &hb_auto_work, 12 * HZ);',
    'hb_read_pipeline(',
    'bool hmbird_pad2p_waited_too_long(unsigned long runnable_at)',
):
    assert hook in pad2p, f'missing hook in hmbird_pad2p.c: {hook}'
kfunc = (vendor / 'hmbird_kfunc.c').read_text()
assert 'HMBIRD_SCHED_PROP_PREFER_CPU_SET' in kfunc, 'missing disjoint prefer_cpu guard in hmbird_kfunc.c'
assert 'get_oplus_ext_entity_ro(p)' in kfunc, 'hb_bpf_task_sched_prop must use read-only owner-checked lookup'
assert 'READ_ONCE(rq->clock)' in kfunc, 'hb_bpf_cpuperf_set must avoid cross-CPU rq_clock() WARN_ON_ONCE'
assert 'BTF_ID_FLAGS(func, hb_bpf_task_sched_class);' in kfunc, 'missing ColorOS 16 legacy hb_bpf_task_sched_class kfunc'
assert 'BTF_ID_FLAGS(func, hb_bpf_locking_state_systrace_c);' in kfunc, 'missing ColorOS 16 legacy hb_bpf_locking_state_systrace_c kfunc'
common_h = (vendor / 'hmbird_common.h').read_text()
assert 'struct task_struct\t\t*owner;' in common_h, 'missing owner field in struct scx_entity'
assert 'get_oplus_ext_entity_ro' in common_h, 'missing get_oplus_ext_entity_ro decl'
hb2_c = (vendor / 'hmbird_II/hmbird_II.c').read_text()
assert 'tsk->pid == orig->pid' in hb2_c and 'scx == orig_scx' in hb2_c, 'missing dup_task_struct parent guard in hmbird_II.c'
assert '!hmbird_pad2p_waited_too_long(READ_ONCE(p->scx.runnable_at))' in hb2_c, 'missing starvation veto guard in hmbird_II.c'
assert 'register_trace_android_vh_scx_set_cpus_allowed(trace_set_cpus_allowed_common' not in hb2_c, 'conflicting native set_cpus_allowed hook still active'
sysctl_c = (vendor / 'hmbird_II/hmbird_II_sysctl.c').read_text()
assert 'hmbird_topapp_boost_set_default();' in sysctl_c, 'missing default SM8750 topapp_boost init'
assert 'unsigned int val_u32 = 0;' in sysctl_c, 'missing cfg_cpus u32 fix'
main_c = (vendor / 'main.c').read_text()
assert 'hmbird_pad2p_init();' in main_c and 'hmbird_pad2p_exit();' in main_c, 'missing hmbird_pad2p init/exit in main.c'
pool_code = main_c[main_c.index('#define SCX_ENTITY_SLOTS'):main_c.index('void locking_state_systrace_c')]
clear_code = ''
ext = (ROOT / 'src/common/kernel/sched/ext.c').read_text()
timeout = ext[ext.index('if (ops->timeout_ms)'):ext.index('WRITE_ONCE(scx_watchdog_timeout, timeout);')]
stubs = r"""
#include <assert.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <errno.h>
#include <fcntl.h>
typedef int atomic_t;
typedef uint64_t u64;
typedef struct cpumask { unsigned long bits[1]; } cpumask_t;
#define ATOMIC_INIT(x) (x)
#define atomic_read(p) (*(p))
#define atomic_set(p,v) (*(p)=(v))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,v) ((x)=(v))
#define smp_load_acquire(p) (*(p))
#define smp_store_release(p,v) (*(p)=(v))
#define likely(x) (x)
#define unlikely(x) (x)
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
#define rcu_dereference(x) (x)
#define SCX_DISABLED 0
#define SCX_ENABLED 1
#define SCX_EXIT_NONE 0
#define SCX_WATCHDOG_MAX_TIMEOUT 30000
#define HZ 1000
#define min_t(t,a,b) ((a)<(b)?(a):(b))
#define time_after_eq(a,b) ((long)((a)-(b)) >= 0)
#define msecs_to_jiffies(x) (x)
#define pr_warn(...) ((void)0)
#define pr_warn_once(...) ((void)0)
#define pr_info(...) ((void)0)
#define pr_warn_ratelimited(...) ((void)0)
#define mutex_lock(x) ((void)0)
#define mutex_unlock(x) ((void)0)
#define down_read(x) ((void)0)
#define up_read(x) ((void)0)
#define DEFINE_RAW_SPINLOCK(x) int x
#define raw_spin_lock_irqsave(l, f) do { (void)(l); (f) = 0; } while (0)
#define raw_spin_unlock_irqrestore(l, f) do { (void)(l); (void)(f); } while (0)
#define strscpy(d,s,n) snprintf(d,n,"%s",s)
#define scnprintf snprintf
#define for_each_online_cpu(i) for ((i)=0;(i)<2;(i)++)
#define cpufreq_cpu_get(cpu) (&cluster[cpu])
#define cpufreq_cpu_put(p) ((void)0)
#define kobject_name(x) (*(x))
#define IS_ERR(x) false
#define PTR_ERR(x) (-EIO)
#define filp_close(f,p) ((void)0)
#define queue_delayed_work(...) ((void)0)
#define mod_delayed_work(...) (++queued)
#define queue_work(wq, w) (++restore_queued)
#define HB_CMD_ATTACH 1
#define HB_CMD_DETACH 2
#define PF_KTHREAD 0x00200000
#define PF_NO_SETAFFINITY 0x04000000
#define SCA_USER 0x02
#define SCA_MIGRATE_DISABLE 0x04
#define SCA_MIGRATE_ENABLE 0x08
#define swap(a, b) do { typeof(a) __tmp = (a); (a) = (b); (b) = __tmp; } while (0)

static int queued, restore_queued, requests, stops, enabled, ack, delay, fail_cpu=-1, writes, sock_err;
static int game=42, manager=1, restore_calls;
static unsigned long jiffies;
static unsigned int hb_auto_attach=1;
static bool hb_auto_attached;
static char hb_attached_pkg[40];
static cpumask_t sim_online = {{ 0xff }};
static cpumask_t sim_possible = {{ 0xff }};
static cpumask_t sim_resv = {{ 0xf0 }};
static cpumask_t sim_excl = {{ 0x00 }};
#define cpu_online_mask (&sim_online)
static inline void cpumask_clear(cpumask_t *m) { m->bits[0] = 0; }
static inline void cpumask_copy(cpumask_t *d, const cpumask_t *s) { d->bits[0] = s->bits[0]; }
static inline void cpumask_or(cpumask_t *d, const cpumask_t *a, const cpumask_t *b) { d->bits[0] = a->bits[0] | b->bits[0]; }
static inline void cpumask_andnot(cpumask_t *d, const cpumask_t *a, const cpumask_t *b) { d->bits[0] = a->bits[0] & ~b->bits[0]; }
static inline bool cpumask_empty(const cpumask_t *m) { return m->bits[0] == 0; }
static inline bool cpumask_equal(const cpumask_t *a, const cpumask_t *b) { return a->bits[0] == b->bits[0]; }
static inline bool cpumask_intersects(const cpumask_t *a, const cpumask_t *b) { return (a->bits[0] & b->bits[0]) != 0; }
static inline bool cpumask_test_cpu(int cpu, const cpumask_t *m) { return cpu >= 0 && cpu < 64 && ((m->bits[0] & (1UL << cpu)) != 0); }
static inline unsigned int cpumask_weight(const cpumask_t *m) { return (unsigned int)__builtin_popcountll(m->bits[0]); }
#define HMBIRD_SCHED_PROP_PREFER_CPU_SHIFT 8
#define HMBIRD_SCHED_PROP_PREFER_CPU_MASK  (0xffUL << HMBIRD_SCHED_PROP_PREFER_CPU_SHIFT)
#define HMBIRD_SCHED_PROP_PREFER_CPU_SET   (1UL << 23)

struct work_struct { int dummy; };
struct ctl_table { int dummy; };
struct rq { int cpu; };
struct sched_class { int id; };
static struct sched_class ext_cls = { 1 }, rt_cls = { 2 };
struct sched_class *addr_ext_sched_class = &ext_cls;
struct task_struct {
    int pid;
    int tgid;
    unsigned int flags;
    int exit_state;
    int usage;
    int migration_pending;
    struct sched_class *sched_class;
    cpumask_t cpus_mask;
    unsigned int nr_cpus_allowed;
    cpumask_t *user_cpus_ptr;
};
struct hb_pipe_pair {
    pid_t tid;
    int cpu;
};
struct scx_entity {
    struct task_struct *owner;
    unsigned long sched_prop;
    unsigned long scx_hmbird_user_affinity;
    unsigned long scx_mask_flag;
    cpumask_t cpus_mask_back;
    int stage;
    int pipeline;
};
struct affinity_context {
    const cpumask_t *new_mask;
    cpumask_t *user_mask;
    unsigned int flags;
};
static struct scx_entity sim_scx_pool[32768];
static inline int refcount_read(int *u) { return *u; }
static inline struct task_struct *tryget_task_struct(struct task_struct *p) {
    if (!p->usage) return NULL;
    p->usage++;
    return p;
}
static inline void put_task_struct(struct task_struct *p) {
    assert(p->usage > 0);
    p->usage--;
}
static inline const cpumask_t *task_cpu_possible_mask(struct task_struct *p) { (void)p; return &sim_possible; }
static inline void cfg_cpus_get(cpumask_t *excl, cpumask_t *resv) { *excl = sim_excl; *resv = sim_resv; }
static int set_cpus_allowed_ptr(struct task_struct *p, const cpumask_t *mask) {
    restore_calls++;
    p->cpus_mask = *mask;
    p->nr_cpus_allowed = cpumask_weight(mask);
    return 0;
}

struct scx_sched { struct { const char *name; } ops; int exit_kind; };
static struct scx_sched root = {{"hmbird_II"},0};
struct scx_sched *scx_root=&root;
static bool scx_enabled(void) { return enabled; }
void get_scx_state(int *active,int *state) { *active=enabled; *state=enabled; }
static void msleep(int ms) { if (delay && !--delay) enabled=1; }
static int hmbird_get_manager_pid(void) { return manager; }
static void hb_setprop_ctl_start_manager(void) { manager=1; }
static int hb_read_game_pid(char *s,size_t n) { strscpy(s,"game",n); return game; }
static struct hb_pipe_pair sim_pipe[6];
static int sim_pipe_cnt;
static struct task_struct *sim_tasks[8];
static int sim_task_cnt;
static int sim_tl[2], sim_mul_tl[2], sim_apply_imm[2], sim_tune_writes;
static int hb_read_pipeline(struct hb_pipe_pair *out, int max_nr) {
    int n = sim_pipe_cnt < max_nr ? sim_pipe_cnt : max_nr;
    for (int i = 0; i < n; i++) out[i] = sim_pipe[i];
    return n;
}
static struct task_struct *hb_lookup_game_task(pid_t tid, pid_t game_pid) {
    for (int i = 0; i < sim_task_cnt; i++) {
        struct task_struct *t = sim_tasks[i];
        if (t && t->pid == tid && t->tgid == game_pid && !t->exit_state && tryget_task_struct(t))
            return t;
    }
    return NULL;
}
static void hb_write_sysfs_str(const char *path, const char *val) {
    int c = !!strstr(path, "policy6");
    sim_tune_writes++;
    if (strstr(path, "target_loads")) sim_tl[c] = atoi(val);
    else if (strstr(path, "mul_tl")) sim_mul_tl[c] = atoi(val);
    else if (strstr(path, "apply_freq_immediately")) sim_apply_imm[c] = atoi(val);
}
static int hb_socket_cmd(int cmd,const char *pkg) {
    if (cmd==HB_CMD_DETACH) { stops++; enabled=0; return 0; }
    requests++;
    if (sock_err<0) return sock_err;
    if (ack<0) return -EIO;
    if (ack && !delay) enabled=1;
    return 0;
}
struct governor { const char *name; };
static struct governor walt={"walt"}, hb={"hmbird"}, manual={"schedutil"};
struct cpufreq_policy { int cpu; const char *kobj; struct governor *governor; };
static struct cpufreq_policy cluster[]={{0,"policy0",&walt},{1,"policy6",&walt}};
struct file { int cpu; };
static struct file f;
static struct file *filp_open(const char *path,int flags,int mode) {
    f.cpu=!!strstr(path,"policy6"); return &f;
}
static ssize_t kernel_write(struct file *fp,const char *name,size_t n,loff_t *pos) {
    writes++;
    if (fp->cpu==fail_cpu) return n; /* success reported but value did not change */
    cluster[fp->cpu].governor=!strcmp(name,"walt")?&walt:&hb;
    return n;
}
static int proc_douintvec_minmax(const struct ctl_table *t,int write,void *v,size_t *n,loff_t *p) {
    hb_auto_attach=*(unsigned int *)v; return 0;
}
static unsigned long watchdog(const char *name, unsigned int ms) {
    struct { const char *name; unsigned int timeout_ms; } obj={name,ms}, *ops=&obj;
    unsigned long timeout;
""" + timeout + "return timeout; }\n"
cases = r"""
#define poll() hb_auto_work_fn(NULL)
#define both(g) (cluster[0].governor==&(g) && cluster[1].governor==&(g))
static void mode(unsigned int m) {
    assert(!hb_auto_attach_handler(NULL,1,&m,NULL,NULL));
    poll();
}
static struct task_struct make_task(unsigned long mask, unsigned int flags, struct sched_class *cls) {
    struct task_struct t = {
        .flags = flags,
        .usage = 1,
        .sched_class = cls,
        .cpus_mask = {{ mask }},
        .nr_cpus_allowed = (unsigned int)__builtin_popcountll(mask),
    };
    return t;
}
static void test_cpumask_widening(void) {
    struct task_struct control = make_task(0xc0, 0, &ext_cls);      /* ControlLooper: CPUs 6-7 */
    struct task_struct big_pair = make_task(0x30, 0, &ext_cls);     /* CPUs 4-5, all reserved */
    struct task_struct single = make_task(0x40, 0, &ext_cls);       /* Single CPU 6: exempt */
    struct task_struct normal = make_task(0x3f, 0, &ext_cls);       /* CPUs 0-5: overlaps 0-3, exempt */
    struct task_struct kth = make_task(0xc0, PF_KTHREAD, &ext_cls); /* kthread: exempt */
    struct task_struct rt = make_task(0xc0, 0, &rt_cls);            /* RT task: exempt */
    struct task_struct child = make_task(0xff, 0, &ext_cls);
    struct task_struct late = make_task(0xc0, 0, &ext_cls);
    cpumask_t old_user = {{ 0x0f }}, new_user = {{ 0xc0 }}, wide_mask = {{ 0xff }}, pin_mask = {{ 0x80 }};
    struct affinity_context ac = { 0 };
    int done = 0;

    /* Session 1 start: normal CPUs = 0x0f (0-3) because cpus_reserved=0xf0. */
    root.ops.name = "hmbird_II";
    hb_scx_change(NULL, 1);
    assert(hb_mask_active && hb_normal_cpus.bits[0] == 0x0f);

    hb_scx_task_switch_finish(NULL, &control, 1);
    hb_scx_task_switch_finish(NULL, &big_pair, 1);
    hb_scx_task_switch_finish(NULL, &single, 1);
    hb_scx_task_switch_finish(NULL, &normal, 1);
    hb_scx_task_switch_finish(NULL, &kth, 1);
    hb_scx_task_switch_finish(NULL, &rt, 1);

    assert(control.cpus_mask.bits[0] == 0xff && control.nr_cpus_allowed == 8);
    assert(big_pair.cpus_mask.bits[0] == 0xff && big_pair.nr_cpus_allowed == 8);
    assert(single.cpus_mask.bits[0] == 0x40 && single.nr_cpus_allowed == 1);
    assert(normal.cpus_mask.bits[0] == 0x3f && normal.nr_cpus_allowed == 6);
    assert(kth.cpus_mask.bits[0] == 0xc0);
    assert(rt.cpus_mask.bits[0] == 0xc0);
    assert(hb_saved_mask_cnt == 2);

    /* Fork from widened task inherits backup WITHOUT wiping parent's sched_prop (tsk->pid == orig->pid). */
    control.pid = 26617;
    child.pid = 26617;
    struct scx_entity *ctrl_scx = get_oplus_ext_entity(&control);
    assert(ctrl_scx != NULL);
    ctrl_scx->sched_prop = 0x800080UL;
    hb_mask_dup_task(NULL, &child, &control);
    assert(hb_saved_mask_cnt == 3);
    assert(get_oplus_ext_entity_ro(&control) == ctrl_scx && ctrl_scx->sched_prop == 0x800080UL);
    /* Once child gets its own PID, read-only lookup sees NULL (never stale/parent data). */
    child.pid = 29679;
    assert(get_oplus_ext_entity_ro(&child) == NULL);
    hb_mask_free_task(NULL, &child);
    assert(hb_saved_mask_cnt == 2);
    assert(get_oplus_ext_entity_ro(&control) == ctrl_scx && ctrl_scx->sched_prop == 0x800080UL);

    /* PID reuse race: new_task reuses control's PID before late free_task(&control). */
    struct task_struct reused = { .pid = 26617, .usage = 1 };
    assert(get_oplus_ext_entity_ro(&reused) == NULL);
    struct scx_entity *reused_scx = get_oplus_ext_entity(&reused);
    assert(reused_scx == ctrl_scx && reused_scx->sched_prop == 0 && reused_scx->owner == &reused);
    reused_scx->sched_prop = 0x800040UL;
    /* Late free of old owner must NOT wipe the new owner's sched_prop. */
    hb_clear_task_sched_prop(&control);
    assert(get_oplus_ext_entity_ro(&reused) == reused_scx && reused_scx->sched_prop == 0x800040UL);
    /* Free of current owner clears the slot cleanly. */
    hb_clear_task_sched_prop(&reused);
    assert(get_oplus_ext_entity_ro(&reused) == NULL && reused_scx->sched_prop == 0 && reused_scx->owner == NULL);

    /* Official (non-auto_attach) active HMBird session also gets starvation rescue veto relaxation. */
    jiffies = 200;
    assert(!hb_auto_attached && hb_mask_active);
    assert(!hb_waited_too_long(101) && hb_waited_too_long(100));
    jiffies = 0;

    /* Switching into scx mid-session also widens. */
    hb_switching_to_scx(NULL, NULL, &late);
    assert(late.cpus_mask.bits[0] == 0xff && hb_saved_mask_cnt == 3);

    /* Userspace SCA_USER setting 0xc0 on a normal task gets intercepted and swaps user_cpus_ptr. */
    normal.user_cpus_ptr = &old_user;
    ac.new_mask = &new_user; ac.user_mask = &new_user; ac.flags = SCA_USER; done = 0;
    hb_scx_set_cpus_allowed(NULL, &normal, &ac, &done);
    assert(done == 1 && normal.cpus_mask.bits[0] == 0xff && normal.user_cpus_ptr == &new_user && ac.user_mask == &old_user);
    assert(hb_saved_mask_cnt == 4);

    /* Userspace later widening normal explicitly to 0xff via migrate_same drops saved entry. */
    ac.new_mask = &wide_mask; ac.flags = SCA_USER;
    hb_sca_migrate_same(NULL, &normal, &ac);
    assert(hb_saved_mask_cnt == 3);

    /* Userspace pinning big_pair to single CPU 7 drops saved entry and lets core apply it. */
    ac.new_mask = &pin_mask; ac.flags = SCA_USER; done = 0;
    hb_scx_set_cpus_allowed(NULL, &big_pair, &ac, &done);
    assert(done == 0 && hb_saved_mask_cnt == 2);

    /* Rapid disable -> re-enable before restore work runs keeps control's saved 0xc0 across gen 2. */
    hb_scx_change(NULL, 0);
    hb_scx_state_change(NULL, SCX_DISABLED);
    assert(!hb_mask_active && restore_queued == 1);

    hb_scx_change(NULL, 1);
    hb_scx_task_switch_finish(NULL, &control, 1);
    /* Only 'late' (gen 1) is restored; 'control' (bumped to gen 2) stays widened! */
    hb_restore_masks_work_fn(NULL);
    assert(late.cpus_mask.bits[0] == 0xc0 && late.nr_cpus_allowed == 2 && late.usage == 1);
    assert(control.cpus_mask.bits[0] == 0xff && hb_saved_mask_cnt == 1);

    /* Final disable restores ControlLooper cleanly via set_cpus_allowed_ptr(). */
    hb_scx_change(NULL, 0);
    hb_scx_state_change(NULL, SCX_DISABLED);
    hb_restore_masks_work_fn(NULL);
    assert(control.cpus_mask.bits[0] == 0xc0 && control.nr_cpus_allowed == 2 && control.usage == 1);
    assert(hb_saved_mask_cnt == 0 && restore_calls == 2);
}
int main(void) {
    scx_entity_pool = sim_scx_pool;
    assert(watchdog("hmbird_II",0)==2000);
    assert(watchdog("hmbird_II",500)==500);
    assert(watchdog("other",0)==30000);
    assert(watchdog("other",9000)==9000);
    test_cpumask_widening();
    /* Stale manager ACK without a live SCX scheduler. */
    poll();
    assert(!hb_auto_attached && !writes && both(walt) && stops==1);
    for(int i=0;i<1000;i++) poll();
    assert(requests==1);
    /* New process. The scheduler becomes ready after the socket reply. */
    game++; ack=1; delay=3; poll();
    assert(hb_auto_attached && both(hb) && requests==2);
    jiffies=200;
    assert(!hb_waited_too_long(101) && hb_waited_too_long(100));
    jiffies=20;
    assert(hb_waited_too_long(ULONG_MAX-79));
    /* Watchdog detaches while game_pid is still valid. */
    enabled=0; hb_scx_change(NULL,0);
    assert(queued==1);
    poll();
    assert(!hb_auto_attached && both(walt) && !hb_waited_too_long(0));
    for(int i=0;i<1000;i++) poll();
    assert(requests==2 && stops==2);
    /* Explicit rearm and a partial governor failure. */
    mode(0); fail_cpu=1; mode(1);
    assert(!hb_auto_attached && both(walt) && requests==3 && stops==3);
    fail_cpu=-1; poll(); assert(requests==3);
    game++; poll(); assert(both(hb));
    cluster[0].governor=&manual;
    poll(); assert(hb_auto_attached);
    poll(); assert(!hb_auto_attached && cluster[0].governor==&manual && cluster[1].governor==&walt);
    /* Leave a pre-existing scheduler untouched. */
    game++; enabled=1; int prior=requests;
    poll(); assert(requests==prior && enabled);
    enabled=0; cluster[0].governor=&walt; poll(); assert(both(hb));
    game=0; poll(); assert(!hb_auto_attached && both(walt));
    mode(2); assert(hb_auto_attached && both(hb));
    mode(0); assert(!hb_auto_attached && both(walt));
    root.ops.name="other"; mode(2); assert(!hb_auto_attached && both(walt));
    root.ops.name="hmbird_II"; ack=-1; mode(0); mode(2); prior=requests;
    poll(); assert(requests==prior && !hb_auto_attached);
    /* Transient connect errors (-ECONNREFUSED / -ENOENT / -EAGAIN) retry up to HB_ATTACH_RETRY_MAX before lockout. */
    ack=1; mode(0); game++;
    sock_err=-ECONNREFUSED; mode(1);
    assert(!hb_auto_attached && hb_blocked_pid==0 && hb_attach_retries==1);
    sock_err=-ENOENT; poll();
    assert(!hb_auto_attached && hb_blocked_pid==0 && hb_attach_retries==2);
    sock_err=0; poll();
    assert(hb_auto_attached && both(hb) && hb_attach_retries==0 && hb_blocked_pid==0);
    /* Exhausting transient retries locks out the stuck game PID, while a new PID gets a fresh budget. */
    game=0; poll(); assert(!hb_auto_attached && both(walt));
    game=100; sock_err=-EAGAIN; prior=requests;
    for (int i=0; i<HB_ATTACH_RETRY_MAX; i++) {
        poll();
        assert(!hb_auto_attached && hb_blocked_pid==0 && hb_attach_retries==(unsigned int)(i+1));
    }
    poll();
    assert(!hb_auto_attached && hb_blocked_pid==100 && hb_attach_retries==0);
    assert(requests==prior + HB_ATTACH_RETRY_MAX + 1);
    poll();
    assert(requests==prior + HB_ATTACH_RETRY_MAX + 1);
    game=101; sock_err=-ECONNREFUSED; poll();
    assert(!hb_auto_attached && hb_attach_retries==1);
    sock_err=0; poll();
    assert(hb_auto_attached && both(hb) && hb_attach_retries==0);
    /* Verify official SM8750 governor tunables were applied on auto-attach. */
    assert(sim_tl[0] == 80 && sim_tl[1] == 76 && sim_mul_tl[0] == 0 && sim_mul_tl[1] == 0 && sim_apply_imm[0] == 1 && sim_apply_imm[1] == 1);

    /* Pipeline bridge + stock 6.6 bind_list conflict relaxation + dynamic cloud update + clean exit restore. */
    struct task_struct t_main = { .pid = 17579, .tgid = 101, .usage = 1, .sched_class = &ext_cls, .cpus_mask = {{ 0x3f }}, .nr_cpus_allowed = 6 };
    struct task_struct t_rhi  = { .pid = 17802, .tgid = 101, .usage = 1, .sched_class = &ext_cls, .cpus_mask = {{ 0xff }}, .nr_cpus_allowed = 8 };
    struct task_struct t_ren  = { .pid = 18887, .tgid = 101, .usage = 1, .sched_class = &ext_cls, .cpus_mask = {{ 0xff }}, .nr_cpus_allowed = 8 };
    struct task_struct t_ren2 = { .pid = 19999, .tgid = 101, .usage = 1, .sched_class = &ext_cls, .cpus_mask = {{ 0xff }}, .nr_cpus_allowed = 8 };
    sim_tasks[0] = &t_main; sim_tasks[1] = &t_rhi; sim_tasks[2] = &t_ren; sim_tasks[3] = &t_ren2;
    sim_task_cnt = 4;
    sim_pipe[0] = (struct hb_pipe_pair){ 17579, 7 };
    sim_pipe[1] = (struct hb_pipe_pair){ 17802, 6 };
    sim_pipe[2] = (struct hb_pipe_pair){ 18887, 5 };
    sim_pipe_cnt = 3;
    hb_scx_change(NULL, 1);
    poll();
    assert(get_oplus_ext_entity_ro(&t_main)->sched_prop == (HMBIRD_SCHED_PROP_PREFER_CPU_SET | (0x80UL << 8)));
    assert(get_oplus_ext_entity_ro(&t_rhi)->sched_prop  == (HMBIRD_SCHED_PROP_PREFER_CPU_SET | (0x40UL << 8)));
    assert(get_oplus_ext_entity_ro(&t_ren)->sched_prop  == (HMBIRD_SCHED_PROP_PREFER_CPU_SET | (0x20UL << 8)));
    /* Stock bind_list (0x3f) blocked target CPU 7 -> widened to 0xff! */
    assert(t_main.cpus_mask.bits[0] == 0xff && t_main.nr_cpus_allowed == 8);
    /* Subsequent userspace SCA_USER re-pin to 0x3f is intercepted while bridged. */
    cpumask_t gold_mask = {{ 0x3f }}, prev_user = {{ 0xff }};
    t_main.user_cpus_ptr = &prev_user;
    struct affinity_context ac_bind = { .new_mask = &gold_mask, .user_mask = &gold_mask, .flags = SCA_USER };
    int done_bind = 0;
    hb_scx_set_cpus_allowed(NULL, &t_main, &ac_bind, &done_bind);
    assert(done_bind == 1 && t_main.cpus_mask.bits[0] == 0xff);
    /* Dynamic cloud/render-thread update: replace 18887->5 with 19999->4. */
    sim_pipe[2] = (struct hb_pipe_pair){ 19999, 4 };
    poll();
    assert((get_oplus_ext_entity_ro(&t_ren)->sched_prop & HMBIRD_SCHED_PROP_PREFER_CPU_SET) == 0);
    assert(get_oplus_ext_entity_ro(&t_ren2)->sched_prop == (HMBIRD_SCHED_PROP_PREFER_CPU_SET | (0x10UL << 8)));
    /* Game exits -> prefer_cpu cleared, t_main mask restored to 0x3f, governor back to walt. */
    game = 0;
    poll();
    assert(!hb_auto_attached && both(walt));
    assert((get_oplus_ext_entity_ro(&t_main)->sched_prop & HMBIRD_SCHED_PROP_PREFER_CPU_SET) == 0);
    assert((get_oplus_ext_entity_ro(&t_rhi)->sched_prop  & HMBIRD_SCHED_PROP_PREFER_CPU_SET) == 0);
    assert((get_oplus_ext_entity_ro(&t_ren2)->sched_prop & HMBIRD_SCHED_PROP_PREFER_CPU_SET) == 0);
    assert(t_main.cpus_mask.bits[0] == 0x3f && t_main.nr_cpus_allowed == 6);
    assert(t_main.usage == 1 && t_rhi.usage == 1 && t_ren.usage == 1 && t_ren2.usage == 1);

    /* Official native bpf:1 already attached -> auto_attach yields completely without writing tunables. */
    int tune_before = sim_tune_writes;
    game = 202; enabled = 1;
    poll();
    assert(!hb_auto_attached && sim_tune_writes == tune_before);
    return 0;
}
"""
with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / 'auto'
    code = policy[policy.index('#define HB_ATTACH_RETRY_MAX'):]
    prefer_helper = """
static inline void hmbird_sched_prop_set_prefer_cpu(struct task_struct *p, unsigned int cpus, bool set) {
    struct scx_entity *scx = get_oplus_ext_entity(p);
    if (!scx) return;
    if (set)
        scx->sched_prop = (scx->sched_prop & ~HMBIRD_SCHED_PROP_PREFER_CPU_MASK) |
                          (((unsigned long)cpus << HMBIRD_SCHED_PROP_PREFER_CPU_SHIFT) & HMBIRD_SCHED_PROP_PREFER_CPU_MASK) |
                          HMBIRD_SCHED_PROP_PREFER_CPU_SET;
    else
        scx->sched_prop &= ~(HMBIRD_SCHED_PROP_PREFER_CPU_MASK | HMBIRD_SCHED_PROP_PREFER_CPU_SET);
}
"""
    subprocess.run(['cc', '-std=gnu11', '-Werror', '-x', 'c', '-', '-o', exe],
                   input=stubs + pool_code + clear_code + prefer_helper + code + cases, text=True, check=True)
    subprocess.run([exe], check=True)
print('PASS HMBird ACK, cpumask widening/restore, stall, delayed attach, policy rollback, session lockout, rearm, wait and watchdog bounds')
