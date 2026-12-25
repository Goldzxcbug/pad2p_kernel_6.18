#!/usr/bin/env python3
"""walt_fix.py <dir>：WALT（SM8850 SoC 仓库的 kernel/sched/walt，复制到 out/walt 并已执行参考仓
k618_fix618.py 与 scripts/vendor_fix618.py 后）的 6.12 -> 6.18 修复。具备幂等性：新文本已存在
（或删除项的旧文本已消失）则跳过；否则找不到旧文本即报错。"""

import os
import sys

# (文件, 旧文本, 新文本)
EDITS = [
    # 6.18 中 pick_task() 接收 rq_flags（调度类可能借此临时释放 rq 锁，如 sched_ext 的 balance）：
    # migrate_tasks() 持有调用方 pin 住的 rf
    ("walt_halt.c",
     "\t\tnext = pick_task(rq);\n",
     "\t\tnext = pick_task(rq, rf);\t/* op13: 6.18 (scripts/walt_fix.py) */\n"),
    # 6.16 移除 CONFIG_SCHED_DEBUG 并使 rq 时钟检查无条件生效：orf 必须始终携带 RQCF_UPDATED，
    # 否则切回即将下线的 rq 做二次迁移会在 dequeue_task() 触发 assert_clock_updated()（sched.h:1726 WARN，test-70）
    ("walt_halt.c",
     "#ifdef CONFIG_SCHED_DEBUG\n\t/* note the clock update in orf */\n"
     "\torf.clock_update_flags |= RQCF_UPDATED;\n#endif\n",
     "\t/* note the clock update in orf: 6.16+ always (scripts/walt_fix.py) */\n"
     "\torf.clock_update_flags |= RQCF_UPDATED;\n"),
    # 6.18 的 struct binder_transaction 移除 need_reply：等待回复的事务即既非单向也非回复本身
    ("walt_cfs.c",
     "bndrtrans && bndrtrans->need_reply && ",
     "bndrtrans && !bndrtrans->is_async && !bndrtrans->is_reply && "),
    # android_vh_binder_restore_priority 现仅传事务本身，由待恢复优先级的线程调用（6.12 曾显式传入该线程，恒为 current）
    ("walt_cfs.c",
     "static void binder_restore_priority_hook(void *data,\n"
     "\t\t\t\tstruct binder_transaction *bndrtrans, struct task_struct *task)\n{\n",
     "static void binder_restore_priority_hook(void *data,\n"
     "\t\t\t\tstruct binder_transaction *bndrtrans)\n{\n"
     "\tstruct task_struct *task = current;\t/* op13: 6.18 (scripts/walt_fix.py) */\n"),
    # kernel/sched/sched.h 已声明 set_next_entity()（6.18 新增 first 参数）；删去 WALT 自身未使用的陈旧声明
    ("walt_cfs.c",
     "extern void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se);\n",
     ""),
    # 一加 CPU 闭环模块（oplus_bsp_close_loop）通过向 WALT 注册的两个回调调控 governor 利用率，
    # 并请求 WALT 触发调频：本源码树仅调用了第一个回调但两处均未定义，也缺少供 close_loop 调用的函数——
    # 完整移植自 OnePlus 13 自带 WALT（6.6 厂商内核 kernel/sched/walt）
    ("walt.h",
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_FRAME_BOOST)\n#include <frame_boost/frame_group.h>\n#endif\n",
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_FRAME_BOOST)\n#include <frame_boost/frame_group.h>\n#endif\n\n"
     "/* op13: the OnePlus 13's WALT (scripts/walt_fix.py) */\n"
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_CPU_CLOSE_LOOP)\n"
     "extern void walt_cl_update_util_ops(\n"
     "\tunsigned long (*)(int cpu, unsigned long orig, bool ed_active),\n"
     "\tunsigned long (*)(int cpu, unsigned long orig, bool ed_active));\n"
     "extern void walt_trig_cpufreq_update(int cpu);\n"
     "#endif\n"),
    ("cpufreq_walt.c",
     "static unsigned long waltgov_get_util(struct waltgov_cpu *wg_cpu)\n",
     "/* op13: the OnePlus 13's WALT (scripts/walt_fix.py) */\n"
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_CPU_CLOSE_LOOP)\n"
     "static unsigned long cl_util_dummy(int cpu, unsigned long orig, bool ed_active)\n"
     "{\n\treturn orig;\n}\n\n"
     "static unsigned long cl_boost_util_dummy(int cpu, unsigned long orig, bool ed_active)\n"
     "{\n\treturn orig;\n}\n\n"
     "static unsigned long (*walt_cl_util)(int cpu, unsigned long orig, bool ed_active) = cl_util_dummy;\n"
     "static unsigned long (*walt_cl_boost_util)(int cpu, unsigned long orig, bool ed_active) = cl_boost_util_dummy;\n\n"
     "void walt_cl_update_util_ops(\n"
     "\tunsigned long (*cl_util)(int cpu, unsigned long orig, bool ed_active),\n"
     "\tunsigned long (*cl_boost_util)(int cpu, unsigned long orig, bool ed_active))\n"
     "{\n"
     "\twalt_cl_util = cl_util;\n"
     "\twalt_cl_boost_util = cl_boost_util;\n"
     "\tpr_info(\"%s updated\\n\", __func__);\n"
     "}\n"
     "EXPORT_SYMBOL_GPL(walt_cl_update_util_ops);\n\n"
     "void walt_trig_cpufreq_update(int cpu)\n"
     "{\n"
     "\tif (cpu == -1) {\n"
     "\t\tstruct walt_sched_cluster *cluster;\n\n"
     "\t\tfor_each_sched_cluster(cluster) {\n"
     "\t\t\tcpumask_t cluster_online_cpus;\n"
     "\t\t\tunsigned int num_cpus, i = 1;\n"
     "\t\t\tint wflag = WALT_CPUFREQ_BOOST_UPDATE_BIT;\n\n"
     "\t\t\tcpumask_and(&cluster_online_cpus, &cluster->cpus, cpu_online_mask);\n"
     "\t\t\tnum_cpus = cpumask_weight(&cluster_online_cpus);\n\n"
     "\t\t\tfor_each_cpu(cpu, &cluster_online_cpus) {\n"
     "\t\t\t\tif (i == num_cpus)\n"
     "\t\t\t\t\twaltgov_run_callback(cpu_rq(cpu), wflag);\n"
     "\t\t\t\telse\n"
     "\t\t\t\t\twaltgov_run_callback(cpu_rq(cpu), wflag | WALT_CPUFREQ_CONTINUE_BIT);\n"
     "\t\t\t\t++i;\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t} else {\n"
     "\t\twaltgov_run_callback(cpu_rq(cpu), WALT_CPUFREQ_BOOST_UPDATE_BIT);\n"
     "\t}\n"
     "}\n"
     "EXPORT_SYMBOL_GPL(walt_trig_cpufreq_update);\n"
     "#endif\n\n"
     "static unsigned long waltgov_get_util(struct waltgov_cpu *wg_cpu)\n"),
    ("cpufreq_walt.c",
     "\t\tstruct waltgov_cpu *wg_cpu, unsigned int reason)\n{\n\tif (boost_util && boost_util >= *cur_util) {\n",
     "\t\tstruct waltgov_cpu *wg_cpu, unsigned int reason)\n{\n"
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_CPU_CLOSE_LOOP)\t/* op13: the OnePlus 13's WALT (scripts/walt_fix.py) */\n"
     "\tboost_util = walt_cl_boost_util(wg_cpu->cpu, boost_util, wg_cpu->walt_load.ed_active);\n"
     "#endif\n\n"
     "\tif (boost_util && boost_util >= *cur_util) {\n"),
    # 一加 core_ctl.c 在 apply_limits() 的 !CONFIG_OPLUS_FEATURE_SCHED_EXT 分支遗漏了 return 语句，
    # 导致 `if (!cluster->enable)` 意外吞掉了后续的 pipeline 检查。
    ("core_ctl.c",
     "#if (!IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_EXT))\n"
     "\tif (!cluster->enable)\n"
     "#else\n"
     "\tif (!cluster->enable || scx_enabled())\n"
     "\t\treturn cluster->num_cpus;\n"
     "#endif\n",
     "#if (!IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_EXT))\n"
     "\tif (!cluster->enable)\n"
     "\t\treturn cluster->num_cpus;\t/* op13: restore missing return (scripts/walt_fix.py) */\n"
     "#else\n"
     "\tif (!cluster->enable || scx_enabled())\n"
     "\t\treturn cluster->num_cpus;\n"
     "#endif\n"),
]

# sched_ext（HMBird II）：任务进入 SCX 时重置 WALT 的入队/出队状态，并在 SCX 启停切换期间不对
# prev_on_rq / prev_on_rq_cpu 不一致触发 panic（WALT 本身已妥善处理 double_enqueue / double_dequeue
# 记账）。仅在 OP13_HMBIRD=1 时应用。
HMBIRD_EDITS = [
    ("walt.c",
     "\tmemset(wts->prev_window_cpu, 0, sizeof(u32) * WALT_NR_CPUS);\n"
     "\twts->enqueue_after_migration = 0;\n}\n#endif\n",
     "\tmemset(wts->prev_window_cpu, 0, sizeof(u32) * WALT_NR_CPUS);\n"
     "\twts->enqueue_after_migration = 0;\n"
     "\twts->prev_on_rq = 0;\n"
     "\twts->prev_on_rq_cpu = -1;\n}\n#endif\n"),
    ("walt.c",
     "\t/* catch double enqueue */\n"
     "\tif (wts->prev_on_rq == 1) {\n"
     "\t\tWALT_BUG(WALT_BUG_UPSTREAM, p, \"double enqueue detected: task_cpu=%d new_cpu=%d\\n\",\n"
     "\t\t\t task_cpu(p), cpu_of(rq));\n"
     "\t\tdouble_enqueue = true;\n"
     "\t}\n",
     "\t/* catch double enqueue */\n"
     "\tif (wts->prev_on_rq == 1) {\n"
     "\t\tif (!scx_enabled())\n"
     "\t\t\tWALT_BUG(WALT_BUG_UPSTREAM, p, \"double enqueue detected: task_cpu=%d new_cpu=%d\\n\",\n"
     "\t\t\t\t task_cpu(p), cpu_of(rq));\n"
     "\t\tdouble_enqueue = true;\n"
     "\t}\n"),
    ("walt.c",
     "\tif ((p->se.sched_delayed && wts->prev_on_rq == 1)) {\n"
     "\t\tWALT_BUG(WALT_BUG_UPSTREAM, p,\n"
     "\t\t\t\"missed the delayed dequeue: task_cpu=%d deq_cpu=%d\\n\",\n"
     "\t\t\ttask_cpu(p), cpu_of(rq));\n"
     "\t}\n",
     "\tif ((p->se.sched_delayed && wts->prev_on_rq == 1)) {\n"
     "\t\tif (!scx_enabled())\n"
     "\t\t\tWALT_BUG(WALT_BUG_UPSTREAM, p,\n"
     "\t\t\t\t\"missed the delayed dequeue: task_cpu=%d deq_cpu=%d\\n\",\n"
     "\t\t\t\ttask_cpu(p), cpu_of(rq));\n"
     "\t}\n"),
    ("walt.c",
     "\tif (wts->prev_on_rq_cpu >= 0 && wts->prev_on_rq_cpu != cpu_of(rq) &&\n"
     "\t\t\twalt_flag_test(p, WALT_INIT_BIT))\n"
     "\t\tWALT_BUG(WALT_BUG_UPSTREAM, p, \"dequeue cpu %d not same as enqueue %d\\n\",\n"
     "\t\t\t cpu_of(rq), wts->prev_on_rq_cpu);\n",
     "\tif (wts->prev_on_rq_cpu >= 0 && wts->prev_on_rq_cpu != cpu_of(rq) &&\n"
     "\t\t\twalt_flag_test(p, WALT_INIT_BIT) && !scx_enabled())\n"
     "\t\tWALT_BUG(WALT_BUG_UPSTREAM, p, \"dequeue cpu %d not same as enqueue %d\\n\",\n"
     "\t\t\t cpu_of(rq), wts->prev_on_rq_cpu);\n"),
    ("walt.c",
     "\t/* catch double deq */\n"
     "\tif (wts->prev_on_rq == 2) {\n"
     "\t\tWALT_BUG(WALT_BUG_UPSTREAM, p, \"double dequeue detected: task_cpu=%d deq_cpu=%d\\n\",\n"
     "\t\t\t task_cpu(p), cpu_of(rq));\n"
     "\t\tdouble_dequeue = true;\n"
     "\t}\n",
     "\t/* catch double deq */\n"
     "\tif (wts->prev_on_rq == 2) {\n"
     "\t\tif (!scx_enabled())\n"
     "\t\t\tWALT_BUG(WALT_BUG_UPSTREAM, p, \"double dequeue detected: task_cpu=%d deq_cpu=%d\\n\",\n"
     "\t\t\t\t task_cpu(p), cpu_of(rq));\n"
     "\t\tdouble_dequeue = true;\n"
     "\t}\n"),
]


def main(argv):
    d = argv[1]
    edits = list(EDITS)
    if os.environ.get("OP13_HMBIRD", "1") == "1":
        edits.extend(HMBIRD_EDITS)
    n = bad = 0
    for name, old, new in edits:
        path = os.path.join(d, name)
        text = open(path, encoding="utf-8").read()
        if new and new in text:
            continue
        if not new and old not in text:
            continue		# 删除项已完成
        if old not in text:
            print(f"walt_fix: {name}: text to change not found: {old[:60]!r}")
            bad += 1
            continue
        open(path, "w", encoding="utf-8", newline="").write(text.replace(old, new, 1))
        n += 1
    print(f"walt_fix: {n} changes in {d}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
