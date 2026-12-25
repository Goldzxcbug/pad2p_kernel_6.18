#!/usr/bin/env python3
"""Compile the DS patch's policy code on the host. Locks and clocks are simulated."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def added_file(patch, name, *, context=False):
    section = patch.split(f"+++ b/{name}\n", 1)[1].split("diff --git ", 1)[0]
    prefixes = ("+", " ") if context else ("+",)
    return "".join(line[1:] for line in section.splitlines(True) if line.startswith(prefixes))


STUBS = r"""
#include <assert.h>
#include <limits.h>
#include <stdbool.h>
#include <string.h>
#include <sys/types.h>
#define __maybe_unused
#define ATOMIC64_INIT(x) (x)
#define atomic64_inc(p) (++*(p))
#define ATOMIC_INIT(x) (x)
#define atomic_read(p) (*(p))
#define atomic_inc(p) (++*(p))
#define DEFINE_STATIC_KEY_FALSE(name) bool name = false
#define CONFIG_SCHED_INFO 1
#define CONFIG_MEMCG 1
#define CONFIG_LRU_GEN 1
#define DEF_PRIORITY 12
#define MAX_SWAPPINESS 200
#define memory_cgrp_id 0
#define cgroup_subsys_enabled(x) mem_enabled
#define task_css_set(p) (&(p)->css)
#define current_is_kswapd() kswapd
#define cgroup_reclaim(sc) ((sc)->target)
#define lruvec_memcg(lru) ((lru)->memcg)
#define mem_cgroup_online(m) ((m)->online)
#define DEFAULT_PRIO 120
#define arch_scale_cpu_capacity(cpu) ((cpu) >= 2 ? 1024 : 800)
#define SCHED_NORMAL 0
#define SCHED_FIFO 1
#define SCHED_RR 2
#define SCHED_BATCH 3
#define SCHED_IDLE 5
#define UTIL_AVG_UNCHANGED 0x80000000U
#define HZ 250
#define MSEC_PER_SEC 1000
#define USEC_PER_MSEC 1000U
#define NSEC_PER_MSEC 1000000ULL
#define DIV_ROUND_UP(n,d) (((n)+(d)-1)/(d))
#define PF_EXITING 2
#define hash_32(x,b) hash_64(x,b)
#define max_t(t,a,b) max((t)(a),(t)(b))
#define ktime_get_boottime_ns() now_ns
#define for_each_online_cpu(i) for(i=0;i<4;i++)
#define for_each_possible_cpu(i) for(i=0;i<4;i++)
#define static_branch_likely(p) (*(p))
#define likely(x) (x)
#define unlikely(x) (x)
#define raw_spin_lock_irqsave(lock,flags) ((void)(lock),(flags)=0)
#define raw_spin_unlock_irqrestore(lock,flags) ((void)(flags))
#define read_seqcount_begin(p) (*(p))
#define read_seqcount_retry(p,s) (*(p)!=(s))
#define write_seqcount_begin(p) (++*(p))
#define write_seqcount_end(p) (++*(p))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,y) ((x)=(y))
#define EXPORT_SYMBOL_GPL(x)
#define rcu_read_lock()
#define rcu_read_unlock()
#define rcu_dereference(p) (p)
#define time_before(a,b) ((long)((a)-(b))<0)
#define time_after(a,b) time_before(b,a)
#define msecs_to_jiffies(x) (((x)+3)/4)
#define NSEC_PER_USEC 1000
#define SCHED_CAPACITY_SCALE 1024
#define PF_KTHREAD 1
#define UCLAMP_MAX 1
#define max(a,b) ((a)>(b)?(a):(b))
#define clamp(x,a,b) ((x)<(a)?(a):(x)>(b)?(b):(x))
#define clamp_t(t,x,a,b) clamp((t)(x),a,b)
#define hash_64(x,b) ((x)&((1U<<(b))-1))
#define cgroup_ancestor(g,n) ((g)->ancestors[n])
#define same_thread_group(p,q) ((p)->tgid == (q)->tgid)
#define task_dfl_cgroup(p) ((p)->cg)
#define cgroup_id(g) ((g)->kn->id)
#define cgroup_parent(g) ((g)->parent)
#define scx_enabled() scx
#define in_nmi() false
#define for_each_cpu(i,mask) for(i=0;i<4;i++) if((mask)->bits & (1U<<i))
#define cpu_curr(i) running[i]
#define DEFINE_PER_CPU(type,name) type name[4]
#define per_cpu(name,i) name[i]
typedef unsigned long long u64, atomic64_t;
typedef unsigned int seqcount_t, raw_spinlock_t, atomic_t;
struct cpumask { unsigned int bits; };
struct kernfs_node { const char *name; u64 id; };
struct cgroup {
    struct kernfs_node *kn;
    struct cgroup *parent, *ancestors[8];
    int level;
};
struct cgroup_subsys_state { struct cgroup *cgroup; };
struct css_set { struct cgroup *dfl_cgrp; struct cgroup_subsys_state *subsys[1]; };
struct mem_cgroup { struct cgroup_subsys_state css; bool online; };
struct lruvec { struct mem_cgroup *memcg; };
struct scan_control { bool target, proactive, may_swap; int priority; };
static bool kswapd, mem_enabled;
struct uclamp_se { unsigned int value, active; };
struct pid { int level; struct { int nr; } numbers[3]; };
struct task_struct {
    int pid, mm, flags, static_prio, policy, in_iowait;
    int prio, tgid;
    int cpu;
    struct cpumask *cpus_ptr;
    u64 start_boottime;
    struct pid *thread_pid;
    struct cgroup *cg;
    struct css_set css;
    struct uclamp_se uclamp[2];
    struct { u64 sum_exec_runtime; struct { unsigned int util_avg, util_est; } avg; } se;
    struct { u64 run_delay; } sched_info;
};
static bool scx;
static u64 now_ns = 1000000000;
static unsigned long jiffies = HZ;
static struct task_struct *running[4];
"""

WALT_STUBS = r"""
struct find_best_target_env { int ds_cls; };
struct walt_rq { bool idle, rejected; unsigned int util, capacity, latency; };
static struct walt_rq walt_rq[4];
static struct cpumask cpu_array[2][2] = {[1][0]={12}};
static int num_sched_clusters=2;
#define for_each_cpu_and(i,a,b) for(i=0;i<4;i++) if((a)->bits & (b)->bits & (1U<<i))
#define task_cpu(t) ((t)->cpu)
#define cpu_rq(i) (&walt_rq[i])
#define is_max_possible_cluster_cpu(i) ((i)>=2)
#define available_idle_cpu(i) walt_rq[i].idle
#define capacity_of(i) walt_rq[i].capacity
#define cpu_util_without(i,p) walt_rq[i].util
#define walt_get_idle_exit_latency(rq) ((rq)->latency)
#define walt_should_reject_fbt_cpu(rq,p,i,o,e) ((rq)->rejected)
#define uclamp_eff_value(p,k) ((p)->uclamp[k].value)
#define uclamp_task_util(p,cls) ds_sched_util(cls,(p)->se.avg.util_avg,0,(p)->uclamp[1].value)
"""

CASES = r"""
static void group(struct cgroup *cg, struct cgroup *parent, const char *name, u64 id)
{
    static struct kernfs_node nodes[64];
    static int index;

    assert(index < 64);

    if (parent) {
        *cg = *parent;
        cg->level++;
        cg->parent = parent;
    }
    cg->ancestors[cg->level] = cg;
    cg->kn = &nodes[index++];
    *cg->kn = (struct kernfs_node){name, id};
}

static void advance_us(unsigned int us)
{
    now_ns += (u64)us * NSEC_PER_USEC;
    jiffies = now_ns / (4 * NSEC_PER_MSEC);
}

static void advance(unsigned int ms)
{
    advance_us(ms * 1000);
}

static void wake_us(struct task_struct *t, unsigned int elapsed_us,
                    unsigned int run_us, unsigned int wait_us, unsigned int demand)
{
    advance_us(elapsed_us);
    t->se.sum_exec_runtime += (u64)run_us * NSEC_PER_USEC;
    t->sched_info.run_delay += (u64)wait_us * NSEC_PER_USEC;
    ds_sched_note_wakeup(t, demand, (u64)(elapsed_us - run_us - wait_us) * NSEC_PER_USEC);
}

static void wake(struct task_struct *t, unsigned int ms, unsigned int run_us,
                 unsigned int wait_us, unsigned int demand)
{
    wake_us(t, ms * 1000, run_us, wait_us, demand);
}

static void mode(unsigned int value)
{
    ds_reset(&value);
    ds_enabled = !!value;
}

static void expect_no_pressure(struct task_struct *p, unsigned int ms,
                               unsigned int run_us, unsigned int wait_us)
{
    bool pressure;

    ds_reset(NULL);
    for (int i=0;i<20;i++) {
        wake(p,ms,run_us,wait_us,300);
        ds_sched_wake_class(p,&pressure);
        assert(!pressure);
    }
}

static void test_memory(struct task_struct *p, struct cgroup *root,
                        struct cgroup *ds, struct cgroup *a, struct cgroup *b,
                        struct cgroup *enter, struct cgroup *user,
                        struct cgroup *app, struct cgroup *service,
                        struct cgroup *other, struct cgroup *nested)
{
    struct cgroup mem, sibling, outside, collision;
    struct cgroup b_child, foreign_same, foreign_app;
    struct mem_cgroup m = {.online=true};
    struct lruvec lru = {&m};
    struct scan_control sc = {.priority=6, .may_swap=true};
    struct ds_sample s = {.pulse=true, .time=now_ns, .epoch=atomic_read(&ds_epoch),
                          .cgid=cgroup_id(app)};
    group(&mem, ds, "arbitrary-name", 100);
    group(&sibling, ds, "second", 101);
    group(&outside, other, "arbitrary-name", 102);
    group(&collision, ds, "arbitrary-name", 164);
    group(&b_child, b, "app.slice", 200);
    group(&foreign_same, nested, "arbitrary-name", 201);
    group(&foreign_app, &foreign_same, "app", 202);
    p->css=(struct css_set){app,{&m.css}};
    kswapd=mem_enabled=true;
    /* (a) CGv1 flat level-2 hierarchy (/dev/memcg/droidspaces/<container>). */
    m.css.cgroup=&mem;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    /* A real pulse from the classifier populates the memory hint. */
    for (int i=0;i<3;i++) wake(p,8,1000,100,180);
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    assert(ds_scan_swappiness(&lru,&sc,60)==60);
    assert(ds_scan_swappiness(&lru,&sc,0)==0);
    assert(ds_scan_swappiness(&lru,&sc,201)==201);
    assert(ds_mem_hits==1);
    kswapd=false; assert(ds_scan_swappiness(&lru,&sc,160)==160); kswapd=true;
    sc.target=true; assert(ds_scan_swappiness(&lru,&sc,160)==160); sc.target=false;
    sc.proactive=true; assert(ds_scan_swappiness(&lru,&sc,160)==160); sc.proactive=false;
    sc.may_swap=false; assert(ds_scan_swappiness(&lru,&sc,160)==160); sc.may_swap=true;
    sc.priority=5; assert(ds_scan_swappiness(&lru,&sc,160)==160); sc.priority=12;
    m.online=false; assert(ds_scan_swappiness(&lru,&sc,160)==160); m.online=true;
    lru.memcg=NULL; assert(ds_scan_swappiness(&lru,&sc,160)==160); lru.memcg=&m;
    scx=true; assert(ds_scan_swappiness(&lru,&sc,160)==160); scx=false;
    ds_sched_mem_guard=0; assert(ds_scan_swappiness(&lru,&sc,160)==160);
    ds_sched_mem_guard=1;
    assert(ds_mem_hits==1);
    advance(799); assert(ds_scan_swappiness(&lru,&sc,160)==80);
    advance(1); assert(ds_scan_swappiness(&lru,&sc,160)==160);
    s.time=now_ns;
    ds_sched_mem_guard=0; ds_note_mem(p,&s); ds_sched_mem_guard=1;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=&outside; ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=&sibling; ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=&mem; s.pulse=false; ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    s.pulse=true; s.cgid++; ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    s.cgid--; ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=&collision; assert(ds_scan_swappiness(&lru,&sc,160)==160);
    ds_note_mem(p,&s); assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=&mem; assert(ds_scan_swappiness(&lru,&sc,160)==160);
    ds_note_mem(p,&s);
    ds_scx_changed(NULL,1);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    s.epoch=atomic_read(&ds_epoch);
    ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    mode(0); assert(ds_scan_swappiness(&lru,&sc,160)==160);
    mode(2); s.epoch=atomic_read(&ds_epoch); ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    mode(1); assert(ds_scan_swappiness(&lru,&sc,160)==160);
    /* Sustained compute workloads also keep the container memory guard live,
     * and the target swappiness is tunable at runtime.
     */
    p->se.avg.util_avg=580;
    wake(p,8,5000,0,580);
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    ds_sched_mem_swap=60;
    assert(ds_scan_swappiness(&lru,&sc,160)==60);
    assert(ds_scan_swappiness(&lru,&sc,50)==50);
    ds_sched_mem_swap=80;
    p->se.avg.util_avg=0;

    /* (b) CGv2 container-only (level 2 unified hierarchy). */
    ds_reset(NULL);
    m.css.cgroup=a;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    for (int i=0;i<3;i++) wake(p,8,1000,100,180);
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=b;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);

    /* (c) CGv2 delegated deep sub-slices: wakeup on app (level 4) records
     * container hint at level-2 ancestor `a`, protecting all slices of `a`
     * while leaving sibling container `b` and its sub-slices unprotected.
     */
    ds_reset(NULL);
    m.css.cgroup=app;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    for (int i=0;i<3;i++) wake(p,8,1000,100,180);
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=user;
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=enter;
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=service;
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=a;
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=b;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=&b_child;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=app;
    advance(799); assert(ds_scan_swappiness(&lru,&sc,160)==80);
    advance(1); assert(ds_scan_swappiness(&lru,&sc,160)==160);

    /* (d) Reject un-delegated CGv2 where +memory is not enabled on root
     * (level 0) or /droidspaces (level 1).
     */
    ds_reset(NULL);
    s.time=now_ns; s.epoch=atomic_read(&ds_epoch); s.pulse=true; s.cgid=cgroup_id(app);
    m.css.cgroup=root;
    ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=a;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=root;
    for (int i=0;i<3;i++) wake(p,8,1000,100,180);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);

    ds_reset(NULL);
    s.time=now_ns; s.epoch=atomic_read(&ds_epoch);
    m.css.cgroup=ds;
    ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=a;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=ds;
    for (int i=0;i<3;i++) wake(p,8,1000,100,180);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);

    /* Even with a live container hint, kswapd scans of root or /droidspaces stay unprotected. */
    m.css.cgroup=app;
    s.time=now_ns; s.epoch=atomic_read(&ds_epoch);
    ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==80);
    m.css.cgroup=root; assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=ds; assert(ds_scan_swappiness(&lru,&sc,160)==160);

    /* (e) Reject foreign deep hierarchy (/other/droidspaces/arbitrary-name/app, level 4). */
    ds_reset(NULL);
    s.time=now_ns; s.epoch=atomic_read(&ds_epoch); s.pulse=true; s.cgid=cgroup_id(app);
    m.css.cgroup=&foreign_app;
    ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    m.css.cgroup=nested;
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    p->cg=&foreign_app;
    p->css=(struct css_set){&foreign_app,{&m.css}};
    m.css.cgroup=&foreign_app;
    s.cgid=cgroup_id(&foreign_app);
    ds_note_mem(p,&s);
    assert(ds_scan_swappiness(&lru,&sc,160)==160);
    p->cg=app;

    p->css=(struct css_set){};
    kswapd=mem_enabled=false;
}

int main(void)
{
    struct cgroup root = {}, ds, a, b, enter, user, app, system, other, nested, foreign;
    struct cgroup session, service, background;
    struct pid host = {}, sub = {.level=1, .numbers={[1]={5}}};
    struct pid namespaces[8];
    struct cgroup containers[8];
    struct task_struct t[10] = {};
    struct cpumask left = {3}, right = {12};
    unsigned int floor;

    group(&root, NULL, "", 1);
    group(&ds, &root, "droidspaces", 2);
    group(&a, &ds, "arbitrary-name", 3);
    group(&b, &ds, "system.slice", 4);
    group(&enter, &a, "ds-enter", 5);
    group(&user, &a, "user.slice", 6);
    group(&app, &user, "app.slice", 7);
    group(&system, &a, "system.slice", 71);
    group(&other, &root, "other", 9);
    group(&nested, &other, "droidspaces", 10);
    group(&foreign, &nested, "other-container", 11);
    group(&session, &user, "session.slice", 12);
    group(&service, &session, "arbitrary.service", 13);
    group(&background, &user, "background.slice", 14);
    mode(1);
    for (int i=0; i<10; ++i) {
        t[i] = (struct task_struct){.pid=10+i, .mm=1, .start_boottime=1000+i,
            .static_prio=DEFAULT_PRIO, .thread_pid=&sub, .cg=&a, .uclamp={{0,1},{128,1}}};
    }

    t[0].thread_pid=&host;
    t[1].cg=&foreign;
    t[2].cg=&ds;
    for (int i=0; i<=2; ++i) {
        wake(t+i, 10, 500, 1000, 180);
        assert(ds_sched_task_class(t+i)==DS_SCHED_NONE);
    }
    assert(!ds_wakeups && !ds_sched_active_now());
    t[1].cg=&app;
    t[2].cg=&enter;
    t[3].cg=&system;
    t[4].cg=&b;
    assert(ds_sched_task_class(t+3)==DS_SCHED_BG);
    assert(ds_sched_task_class(t+4)==DS_SCHED_ACTIVE);
    sub.numbers[1].nr=1;
    assert(ds_sched_task_class(t+1)==DS_SCHED_BG);
    sub.numbers[1].nr=5;
    for (int j=0; j<3; ++j) {
        wake(t+1, 8, 400, 100, 180);
        wake(t+2, 8, 400, 100, 180);
        wake(t+3, 8, 400, 100, 180);
    }
    assert(ds_wakeups==9 && ds_interactive_hits==2 && ds_sched_active_now());
    assert(ds_sched_task_class(t+1)==DS_SCHED_INTERACTIVE);
    assert(ds_sched_task_class(t+2)==DS_SCHED_INTERACTIVE);
    assert(ds_sched_task_class(t+3)==DS_SCHED_BG);
    assert(ds_sched_task_class(t+4)==DS_SCHED_ACTIVE);
    assert(ds_sched_util(DS_SCHED_INTERACTIVE, 40, 0, 128)==128);
    assert(ds_sched_util(DS_SCHED_INTERACTIVE, 40, 0, 1024)==384);
    assert(ds_sched_util(DS_SCHED_ACTIVE, 40, 0, 1024)==192);
    assert(ds_sched_util(DS_SCHED_BG, 950, 900, 1024)==900);
    assert(ds_sched_util(DS_SCHED_BG, 950, 0, 1024)==768);
    assert(ds_sched_util(DS_SCHED_BG, 950, 0, 500)==500);
    running[0]=t+1; running[2]=t+4;
    assert(ds_sched_cpu_hint(0,&floor) && floor==128);
    assert(!ds_sched_cpu_hint(2,&floor) && floor==128);
    assert(ds_sched_bypass_bouncing(&left) && !ds_sched_bypass_bouncing(&right));
    assert(ds_sched_uncap_smart_freq(&left) && !ds_sched_uncap_smart_freq(&right));
    assert(ds_sched_policy_hold_ns(&left)==20000000 && !ds_sched_policy_hold_ns(&right));
    running[3]=running[0]; running[0]=NULL;
    assert(!ds_sched_policy_active(&left) && ds_sched_policy_active(&right));
    t[1].cg=&b;
    assert(ds_sched_task_class(t+1)==DS_SCHED_ACTIVE);
    t[1].cg=&system;
    assert(ds_sched_task_class(t+1)==DS_SCHED_BG);
    t[1].cg=&app;
    t[1].start_boottime++;
    assert(ds_sched_task_class(t+1)==DS_SCHED_ACTIVE);
    t[1].start_boottime--;
    t[1].se.sum_exec_runtime += DS_MAX_RUN_NS;
    assert(ds_sched_task_class(t+1)==DS_SCHED_ACTIVE);
    advance(20);
    assert(ds_sched_task_class(t+2)==DS_SCHED_ACTIVE && !ds_sched_policy_active(&right));
    assert(t[1].uclamp[1].value==128 && t[1].uclamp[1].active);
    wake(t+4, 10, 500, 0, 120);
    wake(t+4, 10, 500, 2000, 120);
    assert(ds_sched_task_class(t+4)==DS_SCHED_INTERACTIVE);
    wake(t+4, 10, 500, 0, 680);
    assert(ds_sched_task_class(t+4)==DS_SCHED_COMPUTE);
    wake(t+4, 10, 9000, 100, 120);
    assert(ds_compute_hits==2 && ds_sched_task_class(t+4)==DS_SCHED_COMPUTE);
    t[5].se.avg.util_est=UTIL_AVG_UNCHANGED|540;
    assert(ds_sched_task_class(t+5)==DS_SCHED_COMPUTE);
    t[5].se.avg.util_est=UTIL_AVG_UNCHANGED|30;
    t[6].in_iowait=1;
    t[7].static_prio++;
    t[8].policy=SCHED_BATCH;
    for (int i=5; i<=8; ++i) {
        for (int j=0; j<4; ++j) wake(t+i, 10, i==5 ? 10 : 500, 1500, 50);
        assert(ds_sched_task_class(t+i)==DS_SCHED_ACTIVE);
    }
    running[2]=running[3]=NULL;
    advance(900);
    assert(!ds_sched_active_now());
    wake(t+2, 10, 500, 100, 150);
    assert(ds_sched_task_class(t+2)==DS_SCHED_ACTIVE);
    wake(t+2, 10, 500, 2000, 150);
    assert(ds_sched_task_class(t+2)==DS_SCHED_INTERACTIVE);
    t[9].pid=t[2].pid+(1<<DS_HISTORY_BITS);
    wake(t+9, 1, 200, 0, 80);
    assert(ds_sched_task_class(t+9)==DS_SCHED_ACTIVE);
    assert(ds_sched_task_class(t+2)==DS_SCHED_ACTIVE);
    wake(t+2, 10, 500, 2000, 150);
    wake(t+2, 10, 500, 2000, 150);
    assert(ds_sched_task_class(t+2)==DS_SCHED_INTERACTIVE);
    scx=true; ds_scx_changed(NULL, 1);
    assert(!ds_sched_active_now() && ds_sched_task_class(t+2)==DS_SCHED_NONE);
    scx=false; ds_scx_changed(NULL, 0);
    assert(ds_sched_task_class(t+2)==DS_SCHED_ACTIVE);
    mode(0);
    assert(ds_sched_task_class(t+1)==DS_SCHED_NONE);
    mode(2);
    assert(ds_sched_task_class(t)==DS_SCHED_NONE);
    t[1].cg=&foreign;
    assert(ds_sched_task_class(t+1)==DS_SCHED_ACTIVE);
    mode(1);
    assert(ds_sched_task_class(t+1)==DS_SCHED_NONE);

    /* Simultaneous sessions on more than four independent container roots. */
    for (int i=0; i<8; ++i) {
        group(&containers[i], &ds, "guest", 100+i);
        namespaces[i]=sub;
        t[i].thread_pid=&namespaces[i];
        t[i].cg=&containers[i];
        t[i].static_prio=DEFAULT_PRIO;
        t[i].se.avg.util_est=0;
        t[i].in_iowait=0;
        t[i].policy=SCHED_NORMAL;
    }
    for (int round=0; round<3; ++round) {
        advance(16);
        for (int i=0; i<8; ++i) {
            t[i].se.sum_exec_runtime+=500*NSEC_PER_USEC;
            ds_sched_note_wakeup(t+i, 150, 15*NSEC_PER_MSEC);
        }
    }
    for (int i=0; i<8; ++i)
        assert(ds_sched_task_class(t+i)==DS_SCHED_INTERACTIVE);
    mode(0); mode(1);
    for (int i=0; i<8; ++i)
        assert(ds_sched_task_class(t+i)==DS_SCHED_ACTIVE);

    /* A periodic compositor and a low-duty timer can share one session.
     * The former may still have a stale PELT value from its old policy.
     */
    t[1].cg=t[2].cg=&service;
    t[1].policy=SCHED_RR;
    t[1].se.avg.util_avg=900;
    t[2].policy=SCHED_FIFO;
    for (int i=0; i<3; ++i) {
        advance(7);
        t[1].se.sum_exec_runtime+=600000;
        t[2].se.sum_exec_runtime+=90000;
        ds_sched_note_wakeup(t+1, 110, 6200000);
        ds_sched_note_wakeup(t+2, 40, 6800000);
    }
    assert(ds_rt_hits==1 && ds_sched_task_class(t+1)==DS_SCHED_INTERACTIVE);
    assert(ds_sched_task_class(t+2)==DS_SCHED_ACTIVE);
    assert(!ds_sched_enqueue(t+2,0));
    /* The old task still owns CPU 0 (unrelated/idle). Check the destination
     * floor before the switch, with no policy-wide PL, uncap or bouncing override.
     */
    running[0]=t+0;
    t[0].thread_pid=&host;
    assert(ds_sched_enqueue(t+1,0));
    assert(!ds_sched_cpu_hint(0,&floor) && floor==128);
    assert(!ds_sched_cpu_hint(1,&floor) && !floor);
    assert(!ds_sched_bypass_bouncing(&left) && !ds_sched_uncap_smart_freq(&left));
    assert(!ds_sched_policy_hold_ns(&left));
    advance(2);
    assert(!ds_sched_enqueue(t+1,0) && ds_enqueue_hints==1);
    advance(1);
    assert(!ds_sched_cpu_hint(0,&floor) && !floor);
    /* An active container task on CPU 0 contributes its bounded active floor
     * only while the container is live, and drops to zero once idle expires.
     */
    running[0]=t+4;
    assert(!ds_sched_cpu_hint(0,&floor) && floor==128);
    running[0]=t+1;
    assert(ds_sched_cpu_hint(0,&floor) && floor==128);
    assert(ds_sched_policy_active(&left) && !ds_sched_policy_active(&right));
    assert(t[1].policy==SCHED_RR && t[1].uclamp[1].value==128);
    running[0]=NULL;
    t[1].uclamp[1].active=0;
    assert(!ds_sched_enqueue(t+1,0));
    t[1].uclamp[1].active=1;
    ds_sched_enqueue_us=0;
    assert(!ds_sched_enqueue(t+1,0));
    ds_sched_enqueue_us=3000;
    assert(ds_sched_enqueue(t+1,0));
    t[1].policy=SCHED_NORMAL;
    t[1].se.avg.util_avg=0;
    assert(ds_sched_task_class(t+1)==DS_SCHED_ACTIVE);
    mode(0); mode(1);
    wake(t+2,1,100,0,60);
    wake(t+2,1,100,0,60);
    wake(t+2,1,100,0,60);
    assert(ds_sched_task_class(t+2)==DS_SCHED_INTERACTIVE);
    assert(ds_sched_enqueue(t+2,0));
    scx=true; ds_scx_changed(NULL,1);
    assert(!ds_sched_cpu_hint(0,&floor) && !floor);
    scx=false;
    /* Reopen the global burst gate while the old CPU vote is still young. */
    wake(t+1,0,0,0,0);
    wake(t+1,2,200,1100,120);
    assert(ds_sched_task_class(t+1)==DS_SCHED_INTERACTIVE);
    assert(!ds_sched_cpu_hint(0,&floor) && !floor);
    assert(ds_sched_enqueue(t+1,2));
    assert(!ds_sched_cpu_hint(2,&floor) && floor==128);
    t[2].cg=&background;
    wake(t+2,7,800,1200,150);
    assert(ds_sched_task_class(t+2)==DS_SCHED_BG && !ds_sched_enqueue(t+2,0));
    t[2].cg=&service;
    wake(t+2,7,6200,0,650);
    assert(ds_sched_task_class(t+2)==DS_SCHED_COMPUTE && !ds_sched_enqueue(t+2,0));
    t[2].in_iowait=1;
    wake(t+2,7,800,1200,150);
    assert(ds_sched_task_class(t+2)==DS_SCHED_ACTIVE);
    t[2].thread_pid=&host;
    assert(ds_sched_task_class(t+2)==DS_SCHED_NONE);

    /* Equal period, different duty cycles. Only the heavier fair task
     * needs an enqueue vote. A mode change cancels that vote immediately.
     */
    mode(0); mode(1);
    t[1].cg=&app;
    t[3].cg=&enter;
    for (int i=0; i<3; ++i) {
        advance(8);
        t[1].se.sum_exec_runtime+=500000;
        t[3].se.sum_exec_runtime+=100000;
        ds_sched_note_wakeup(t+1, 100, 7400000);
        ds_sched_note_wakeup(t+3, 40, 7800000);
    }
    assert(ds_sched_task_class(t+3)==DS_SCHED_INTERACTIVE);
    assert(!ds_sched_enqueue(t+3,2));
    assert(ds_sched_enqueue(t+1,2));
    assert(!ds_sched_cpu_hint(2,&floor) && floor==128);
    mode(0);
    assert(!ds_sched_cpu_hint(2,&floor) && !floor);
    assert(!ds_sched_enqueue(t+1,2));
    mode(1);
    wake(t+3,0,0,0,0);
    wake(t+3,2,100,1100,40);
    assert(ds_sched_task_class(t+3)==DS_SCHED_INTERACTIVE);
    assert(!ds_sched_cpu_hint(2,&floor) && !floor);
    assert(ds_sched_enqueue(t+3,2));

    /* Inter-frame down-rate hold stays active briefly after an interactive
     * thread sleeps on the same policy, without leaking soft-cap overrides
     * or surviving SCX/mode resets. Tail enqueue votes survive past 20 ms.
     */
    mode(0); mode(1);
    t[1].cg=&app;
    t[1].policy=SCHED_NORMAL;
    t[1].uclamp[1]=(struct uclamp_se){128,1};
    t[1].se.avg.util_avg=0;
    for (int i=0; i<3; ++i) wake(t+1, 8, 600, 100, 180);
    assert(ds_sched_task_class(t+1)==DS_SCHED_INTERACTIVE);
    running[0]=t+1;
    assert(ds_sched_cpu_hint(0,&floor) && floor==128);
    running[0]=NULL;
    assert(!ds_sched_policy_active(&left) && !ds_sched_bypass_bouncing(&left) &&
           !ds_sched_uncap_smart_freq(&left));
    assert(ds_sched_policy_hold_ns(&left)==20000000 && !ds_sched_policy_hold_ns(&right));
    advance(19);
    assert(ds_sched_policy_hold_ns(&left)==20000000);
    advance(1);
    assert(!ds_sched_policy_hold_ns(&left));

    /* A longer configured down_hold_us must not be clipped by the 20 ms burst gate. */
    ds_sched_down_hold_us=50000;
    for (int i=0; i<2; ++i) wake(t+1, 8, 600, 100, 180);
    advance(18);
    running[0]=t+1;
    assert(ds_sched_cpu_hint(0,&floor) && floor==128);
    running[0]=NULL;
    advance(49);
    assert(ds_sched_policy_hold_ns(&left)==50000000 && !ds_sched_policy_hold_ns(&right));
    advance(1);
    assert(!ds_sched_policy_hold_ns(&left));
    ds_sched_down_hold_us=20000;

    /* Resetting on SCX clears pending inter-frame hold immediately. */
    for (int i=0; i<2; ++i) wake(t+1, 8, 600, 100, 180);
    running[0]=t+1;
    assert(ds_sched_cpu_hint(0,&floor));
    running[0]=NULL;
    assert(ds_sched_policy_hold_ns(&left)==20000000);
    scx=true; ds_scx_changed(NULL,1);
    assert(!ds_sched_policy_hold_ns(&left));
    scx=false;
    for (int i=0; i<3; ++i) wake(t+3, 8, 600, 100, 180);
    assert(!ds_sched_policy_hold_ns(&left));

    /* A 4 ms enqueue vote issued at 19 ms of a burst must remain visible at 22 ms. */
    ds_sched_enqueue_us=4000;
    for (int i=0; i<3; ++i) wake(t+1, 8, 600, 100, 180);
    advance(19);
    assert(ds_sched_enqueue(t+1, 0));
    advance(3);
    assert(!ds_sched_cpu_hint(0,&floor) && floor==128);
    advance(1);
    assert(!ds_sched_cpu_hint(0,&floor) && !floor);
    ds_sched_enqueue_us=3000;

    /* Sub-500us IPC/compositor micro-sleep bursts (like an active SCHED_RR
     * Wayland compositor running ~140us every ~630us) must classify stably as
     * interactive with enqueue pulse, then drop back when idle.
     */
    mode(0); mode(1);
    t[1].cg=&service;
    t[1].policy=SCHED_RR;
    t[1].uclamp[1]=(struct uclamp_se){1024,1};
    t[1].se.avg.util_avg=231;
    for (int i=0; i<10; ++i) wake_us(t+1, 630, 140, 0, 231);
    assert(ds_sched_task_class(t+1)==DS_SCHED_INTERACTIVE);
    assert(ds_sched_enqueue(t+1, 0));
    assert(!ds_sched_cpu_hint(0,&floor) && floor==384);
    /* A brief 10us epoll wake mid-burst must not wipe interactive state. */
    wake_us(t+1, 400, 10, 0, 231);
    assert(ds_sched_task_class(t+1)==DS_SCHED_INTERACTIVE);
    /* Going quiet (50us every 100ms) drops cleanly back to active. */
    wake(t+1, 100, 50, 0, 40);
    assert(ds_sched_task_class(t+1)==DS_SCHED_ACTIVE);
    /* Heavy 60fps frame renderer (6ms run, 10ms sleep) stays interactive,
     * while a busy micro-wake spinner (200us run, 50us sleep) is rejected.
     */
    t[1].policy=SCHED_NORMAL;
    t[1].se.avg.util_avg=320;
    for (int i=0; i<3; ++i) wake(t+1, 16, 6000, 0, 320);
    assert(ds_sched_task_class(t+1)==DS_SCHED_INTERACTIVE);
    assert(ds_sched_enqueue(t+1, 1));
    mode(0); mode(1);
    for (int i=0; i<40; ++i) wake_us(t+1, 250, 200, 0, 300);
    assert(ds_sched_task_class(t+1)!=DS_SCHED_INTERACTIVE);
    /* Once ds_last_wake expires, ds_sched_cpu_hint skips work even with
     * non-zero ds_sched_uclamp_min.
     */
    running[0]=t+4;
    advance(900);
    assert(!ds_sched_cpu_hint(0,&floor) && !floor);
    running[0]=NULL;
    t[1].cg=&app;
    t[1].uclamp[1]=(struct uclamp_se){128,1};
    t[1].se.avg.util_avg=0;

    /* Only gate the extra reschedule. Preserve an explicit priority
     * advantage and exercise both same-process and unrelated threads.
     */
    assert(ds_sched_preempt_guard == 1 && ds_sched_pressure == DS_PRESSURE_OFF);
    t[1].tgid=t[2].tgid=12;
    t[1].prio=t[2].prio=120;
    assert(!ds_sched_allow_preempt(t+1,t+2));
    t[2].prio=121;
    assert(ds_sched_allow_preempt(t+1,t+2));
    t[2].tgid=14;
    t[2].prio=119;
    assert(!ds_sched_allow_preempt(t+1,t+2));
    t[2].prio=120;
    assert(ds_sched_allow_preempt(t+1,t+2));
    ds_sched_preempt_guard=0;
    t[2].tgid=12;
    assert(ds_sched_allow_preempt(t+1,t+2));
    assert(ds_preempt_skips==2 && ds_preempt_hints==3);
    ds_sched_preempt_guard=1;

    /* Regular 8 ms cycles with 35% execution. Aggregate wait is high
     * even though each individual queue delay is below one millisecond.
     */
    mode(0); mode(1);
    bool pressure;
    struct task_struct *p=t+1;
    p->uclamp[1].value=1024;
    p->se.avg.util_avg=280;
    expect_no_pressure(p,8,2800,800);
    assert(!ds_pressure_windows && !ds_pressure_enqueues && !ds_pressure_votes);
    ds_sched_pressure=DS_PRESSURE_BOTH;
    ds_reset(NULL);
    wake(p,8,2800,800,280);
    wake(p,8,2800,800,280);
    ds_sched_wake_class(p,&pressure);
    assert(!pressure);
    wake(p,8,2800,800,280);
    ds_sched_wake_class(p,&pressure);
    assert(pressure && ds_pressure_windows);
    unsigned int last=ds_pressure_enqueues, prime=ds_pressure_prime;
    assert(ds_sched_enqueue(p,2));
    assert(ds_pressure_enqueues==last+1 && ds_pressure_prime==prime+1);
    assert(!ds_pressure_votes); /* normal interactive vote */
    wake(p,8,2800,100,280);
    ds_sched_wake_class(p,&pressure);
    assert(pressure);
    wake(p,8,2800,100,280);
    ds_sched_wake_class(p,&pressure);
    assert(!pressure);

    /* More than 4 ms of work can still be periodic. Keep the compute
     * class and its ordinary cpufreq limits while allowing placement.
     */
    p->se.avg.util_avg=580;
    for (int i=0;i<2;i++) wake(p,8,4600,700,580);
    assert(ds_sched_wake_class(p,&pressure)==DS_SCHED_COMPUTE && pressure);
    assert(ds_sched_enqueue(p,0));
    running[0]=p;
    assert(!ds_sched_cpu_hint(0,&floor) && floor==384);
    assert(!ds_sched_bypass_bouncing(&left) && !ds_sched_uncap_smart_freq(&left));
    assert(ds_pressure_votes==1);
    running[0]=NULL;
    p->cg=&enter;
    ds_sched_wake_class(p,&pressure);
    assert(!pressure);
    p->cg=&app;
    advance(16);
    ds_sched_wake_class(p,&pressure);
    assert(!pressure);
    /* Pressure-only votes must never leak into placement-only runs.
     * Keep the independent interactive vote in all four configurations.
     */
    for (int m=0;m<=3;m++) {
        bool placement=m==DS_PRESSURE_BOTH || m==DS_PRESSURE_PLACEMENT;
        bool vote=m==DS_PRESSURE_BOTH || m==DS_PRESSURE_VOTE;
        unsigned int votes=ds_pressure_votes;

        ds_sched_pressure=m;
        ds_reset(NULL);
        assert(!ds_sched_cpu_hint(0,&floor) && !floor);
        p->se.avg.util_avg=580;
        for (int i=0;i<3;i++) wake(p,8,4600,700,580);
        assert(ds_sched_wake_class(p,&pressure)==DS_SCHED_COMPUTE);
        assert(pressure==placement);
        assert(ds_sched_enqueue(p,0)==vote);
        assert(!ds_sched_enqueue(p,0));
        assert(ds_pressure_votes==votes+vote);
        assert(!ds_sched_cpu_hint(0,&floor) && floor==(vote ? 384 : 0));
        p->se.avg.util_avg=280;
        for (int i=0;i<3;i++) wake(p,8,2800,800,280);
        assert(ds_sched_wake_class(p,&pressure)==DS_SCHED_INTERACTIVE);
        assert(pressure==placement && ds_sched_enqueue(p,0));
        assert(ds_pressure_votes==votes+vote);
    }
    ds_sched_pressure=DS_PRESSURE_BOTH;
    p->policy=SCHED_BATCH;
    expect_no_pressure(p,8,2800,800);
    p->policy=SCHED_RR;
    expect_no_pressure(p,8,2800,800);
    p->policy=SCHED_NORMAL;
    p->static_prio=DEFAULT_PRIO+1;
    expect_no_pressure(p,8,2800,800);
    p->static_prio=DEFAULT_PRIO;
    p->in_iowait=1;
    expect_no_pressure(p,8,2800,800);
    p->in_iowait=0;
    p->cg=&background;
    expect_no_pressure(p,8,2800,800);
    p->cg=&app;
    expect_no_pressure(p,16,5600,1800); /* only one cycle per window */
    expect_no_pressure(p,8,6300,800);    /* compute bound */
    expect_no_pressure(p,8,1000,800);    /* low duty */
    expect_no_pressure(p,8,2800,100);    /* little queueing */
    expect_no_pressure(p,1,700,150);     /* too little sleep */
    mode(0); mode(1);
    wake(p,8,2800,800,280);
    wake(p,8,2800,800,280);
    p->start_boottime++;
    wake(p,8,2800,800,280);
    ds_sched_wake_class(p,&pressure);
    assert(!pressure);
    for (int i=0;i<2;i++) wake(p,8,2800,800,280);
    ds_sched_wake_class(p,&pressure);
    assert(pressure);
    scx=true; ds_scx_changed(NULL,1);
    ds_sched_wake_class(p,&pressure);
    assert(!pressure);
    scx=false;
    ds_sched_wake_class(p,&pressure);
    assert(!pressure);

    mode(1);
    struct task_struct memtask={.pid=777, .mm=1, .start_boottime=456,
        .thread_pid=&sub, .cg=&app, .static_prio=DEFAULT_PRIO};
    test_memory(&memtask,&root,&ds,&a,&b,&enter,&user,&app,&service,&other,&nested);

    /* Run the actual WALT idle-prime search against two candidate CPUs. */
    struct find_best_target_env env={DS_SCHED_COMPUTE};
    p->se.avg.util_avg=580;
    walt_rq[2]=walt_rq[3]=(struct walt_rq){true,false,100,1024,2};
    p->cpu=3;
    p->cpus_ptr=&right;
    assert(ds_idle_prime(p,&env)==3);
    walt_rq[3].latency=5;
    assert(ds_idle_prime(p,&env)==2);
    walt_rq[2].idle=false;
    assert(ds_idle_prime(p,&env)==3);
    walt_rq[3].rejected=true;
    assert(ds_idle_prime(p,&env)==-1);
    walt_rq[3].rejected=false;
    walt_rq[3].capacity=650;
    assert(ds_idle_prime(p,&env)==-1);
    walt_rq[3].capacity=1024;
    p->cpus_ptr=&left;
    assert(ds_idle_prime(p,&env)==-1);
    p->cpus_ptr=&right;
    p->uclamp[1].value=128;
    assert(ds_idle_prime(p,&env)==-1);
    p->uclamp[1].value=1024;
    num_sched_clusters=1;
    assert(ds_idle_prime(p,&env)==-1);
    return 0;
}
"""


def main():
    patch = (ROOT / "tools/patches/ds-sched-core.patch").read_text()
    header = added_file(patch, "include/linux/ds_sched.h")
    enum = header[header.index("enum ds_sched_class"):header.index("#ifdef CONFIG_UCLAMP_TASK")]
    source = added_file(patch, "kernel/sched/ds_sched.c")
    policy = source[source.index("static unsigned int ds_sched_mode"):source.index("#ifdef CONFIG_SYSCTL")]
    scan = added_file(patch, "mm/vmscan.c")
    assert "swappiness = ds_scan_swappiness(lruvec, sc, swappiness);" in scan
    scan = scan[scan.index("static int ds_scan_swappiness("):].split("\n}", 1)[0] + "\n}\n"
    assert "register_trace_android_vh_scx_enabled(ds_scx_changed" in source
    assert "get_task_comm" not in patch and "->comm" not in patch
    assert "ds_sched_anland" not in patch and "kernel/sched/core.c" not in patch
    assert "uclamp_eff_get" not in patch
    walt = (ROOT / "scripts/walt-ds-sched.patch").read_text()
    assert "__sched_set_group_id" not in walt and "for_each_process_thread" not in walt
    assert "ds_sched_cpu_hint(j, &ds_floor)" in walt
    assert "ds_sched_note_wakeup(p, wts->demand_scaled" in walt
    assert "ds_sched_enqueue(p, cpu_of(rq))" in walt
    assert "interactive && cpu == task_cpu(task) && available_idle_cpu(cpu)" in walt
    assert "ds_cls >= DS_SCHED_ACTIVE" in walt
    assert "ds_sched_allow_preempt(p, c))" in walt
    assert "fbt_env.fastpath = DS_IDLE_PRIME_FASTPATH" in walt
    # A closing brace can match an unchanged line of unified diff context.
    cfs = added_file(walt, "walt_cfs.c", context=True)
    search = cfs.split("static int ds_idle_prime(", 1)[1].split("\n}", 1)[0]
    idle = "static int ds_idle_prime(" + search + "\n}\n"
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "ds_sched"
        for option in ("CONFIG_MEMCG", "CONFIG_LRU_GEN"):
            subprocess.run(["cc", "-std=gnu11", "-fsyntax-only", "-Werror", "-x", "c", "-"],
                           input=STUBS + f"\n#undef {option}\n" + enum + policy, text=True, check=True)
        subprocess.run(["cc", "-std=gnu11", "-O2", "-Werror", "-x", "c", "-", "-o", exe],
                       input=STUBS + enum + policy + scan + WALT_STUBS + idle + CASES,
                       text=True, check=True)
        subprocess.run([exe], check=True)
    print("PASS Droidspaces scope, CFS/RT, preemption guard, per-container MGLRU, pressure modes, idle CPUs, clamps, expiry and SCX")


if __name__ == "__main__":
    main()
