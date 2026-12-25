#!/bin/bash
# build_walt.sh: 构建 WALT（Qualcomm 窗口辅助负载跟踪调度器及其 "walt" cpufreq governor，即 sched-walt）
# 及 OnePlus 的 yield penalty（sched-penalty）——原厂设备一阶段最先加载的两个模块。
#
# sched-walt：取自 SM8850 SoC 仓库的 6.12 WALT（原生支持 sun，见 walt_config.c 的 "SUN"），并启用
# OnePlus 选项（对应 kernel/sched/walt/modules.bzl 注册项）。因它反调 OnePlus 调度器模块
# （sched_assist、frame_boost、task_overload、cpufreq_bouncing），故在 build_vendor.sh 构建完这些模块后
# 于 SoC 树外独立编译；SoC 模块自身仍按关闭 CONFIG_SCHED_WALT（configs/op13_overrides.bzl）对 walt.h 桩编译。
# sched-penalty：取自 OnePlus 13 自有 6.6 vendor 内核（penalty.c），针对 WALT 头文件编译。
# oplus_bsp_close_loop：OnePlus 13 的 CPU 闭环调频模块（纯 Makefile 模块），依赖 WALT 头文件及
# walt_fix.py 从 OnePlus 13 原厂 WALT 移植过来的闭环回调。
#
# 由 build_vendor.sh 在所需的 OnePlus 模块构建完成后调用；随后待重试的 OnePlus 模块（schedinfo：walt_rq）
# 与后置 SoC 模块（hung_task_enh、cpu_mpam：WALT 任务数据）将链接至本脚本产物。
#
# 产物输出到 out/waltmods，模块名写入 out/waltmods.list（build_bootimg.sh 将其作为新增驱动处理，
# boot-full.img 在批次末尾加载），日志位于 out/walt-log。任一模块失败将被跳过，不阻断镜像打包。
set -e
. "$(dirname "$0")/env.sh"
W=$ROOT/out/walt
OUTM=$ROOT/out/waltmods
LOG=$ROOT/out/walt-log
# `build_walt.sh hmbird`：单独构建 HMBird II 的 oplus_bsp_sched_ext（见下文），复用先前构建好的 WALT；
# 由 build_vendor.sh 在二次重试之后调用，因其依赖 oplus_locking_strategy（g_opt_enable），而后者在
# OnePlus 13 树中直到二次重试才构建完成（test-88 曾报符号未定义）
MODE=${1:-}
HMBIRD=${OP13_HMBIRD:-1}
[ -f "$S/Module.symvers" ] || { echo "build_walt: build the SoC modules first"; exit 1; }
CONF=$W/soc-autoconf.h
if [ "$MODE" = hmbird ]; then
	if [ "$HMBIRD" != 1 ]; then
		rm -f "$OUTM/oplus_bsp_sched_ext.ko"
		sed -i '/^oplus_bsp_sched_ext$/d' "$ROOT/out/waltmods.list" 2> /dev/null || true
		echo "build_walt: hmbird skipped (OP13_HMBIRD=0)"
		exit 0
	fi
	[ -f "$W/walt/Module.symvers" ] && [ -f "$CONF" ] || { echo "build_walt: hmbird: no WALT built"; exit 1; }
else
	rm -rf "$W" "$OUTM" "$LOG" && mkdir -p "$W/inc/linux" "$OUTM" "$LOG"
	: > "$ROOT/out/waltmods.list"
	cp -r --reflink=auto "$S/kernel/sched/walt" "$W/walt"
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$W/walt"
	python3 -I "$ROOT/scripts/walt_fix.py" "$W/walt"
	git -C "$ROOT" apply --directory="${W#"$ROOT"/}/walt" "$ROOT/scripts/walt-ds-sched.patch"
	# 将 trace 头文件相对内核 include/trace 的路径（../../kernel/sched/walt）改写为当前工作目录
	sed -i -E "s#(define[[:space:]]+TRACE_INCLUDE_PATH[[:space:]]+)\.[^[:space:]]*#\1$W/walt#" "$W"/walt/*.h
	soc_autoconf "$CONF"
	OMRG=$(find "$ROOT/out/vendor" -path '*cpu/oplus_omrg/oplus_omrg.h' 2>/dev/null | head -1)
	[ -n "$OMRG" ] && ln -sfn "$OMRG" "$W/inc/linux/oplus_omrg.h"
fi
# 汇总所有前置模块符号表（在 hmbird 模式下亦包含后置 SoC 模块符号表）
SYMS="$S/Module.symvers $(find "$ROOT/out/vendor" "$ROOT/out/oplus" "$ROOT/out/extra" "$ROOT/out/soc-late" -name Module.symvers 2>/dev/null | tr '\n' ' ') $(ls "$ROOT"/out/tp-log/*.symvers 2>/dev/null | tr '\n' ' ')"
# OnePlus 为 WALT 启用的编译选项（来自 modules.bzl 的 copts，含 OnePlus 13 闭环调频回调宏）
COPTS="-DCONFIG_OPLUS_ADD_CORE_CTRL_MASK -DCONFIG_OPLUS_FEATURE_SCHED_ASSIST -DCONFIG_OPLUS_SCHED_HALT_MASK_PRT -DCONFIG_OPLUS_FEATURE_FRAME_BOOST -DCONFIG_OPLUS_FEATURE_GEAS -DCONFIG_OPLUS_FEATURE_CPU_CLOSE_LOOP"
[ "$HMBIRD" = 1 ] && COPTS="$COPTS -DCONFIG_OPLUS_FEATURE_SCHED_EXT"
# OnePlus 调度器头文件（sa_fair.h、frame_group.h 等及其每任务结构体定义）必须与实际构建出
# sched_assist 的源码树保持一致（build_vendor.sh 保证整组同源）：优先取 OnePlus 13 预处理树，否则取 OnePlus 15
CPU=$ROOT/src/mods8850/vendor/oplus/kernel/cpu
if find "$ROOT/out/vendor/op13/obj" -name oplus_bsp_sched_assist.ko 2>/dev/null | grep -q . \
		&& [ -f "$ROOT/out/vendormods/oplus_bsp_sched_assist.ko" ]; then
	CPU=$ROOT/out/vendor/op13/tree/vendor/oplus/kernel/cpu
fi
echo "build_walt: OnePlus' scheduler headers from $CPU"
# 将覆盖目录置于 SoC 树 include/ 之前：SoC 树的 sched_assist/ 与 frame_boost/ 链接指向 OnePlus 15 源码
# （sa_fair.h 中的 android_rvh_replace_next_task_fair_handler 签名与每任务结构体）。若用 OnePlus 15
# 头文件编译 WALT 却搭配 OnePlus 13 的 sched_assist（参数多两个），首次调度就会破坏内核栈（test-62）
[ "$MODE" = hmbird ] || oplus_overlay "$W/oinc" "${CPU%/kernel/cpu}"
INCS="-nostdinc -I$W/oinc -I$S/include -I$W/inc -I$CPU/sched -I$CPU -idirafter $C"
# kmake <模块目录> <日志文件> <附加符号表>
kmake() {
	set +e
	"${KMAKE[@]}" M="$1" modules -j"$J" KBUILD_EXTRA_SYMBOLS="$3" NOSTDINC_FLAGS="$INCS" \
		KCFLAGS="-Wno-error -include $CONF" > "$2" 2>&1
	local rc=$?
	set -e
	return $rc
}

# oplus_bsp_sched_ext：HMBird II，即 OnePlus 的 sched_ext 调度器驱动（src/hmbird：由 Shaosu 将
# OnePlus 15 开源版移植至 6.18 与 ColorOS 17），用于替代 OnePlus 13 原厂的 /proc 占位模块。
# ColorOS 提供对应的 BPF 程序（OPD2413 上的 libhmbird_v1/v2），由管理服务在 6.12/6.18 内核上加载；
# 若未加载则模块保持空闲。其源码会引用上一级目录的 kernel/sched/sched.h，故在 $W/kernel 建立软链接。
# 在 hmbird 模式下启用 CONFIG_SCHED_WALT 并使用上方匹配的 OnePlus 调度器头文件构建
hmbird() {
	HB=$W/oplus_bsp_sched_ext
	rm -rf "$HB"
	cp -r --reflink=auto "$ROOT/src/hmbird/vendor_ext/oplus_bsp_sched_ext" "$HB"
	cp "$ROOT/scripts/hmbird_auto.h" "$HB/"
	ln -sfn "$C/kernel" "$W/kernel"
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$HB"
	git -C "$ROOT" apply --directory="${HB#"$ROOT"/}" "$ROOT/scripts/hmbird-scx-detach.patch"
	# 修复 hmbird_II_sysctl.c 中的 cfg_cpus()：避免 proc_dointvec 写入 unsigned long 时高 32 位未初始化，
	# 避免持有 raw_spin_lock 时睡眠，校验 cpu_possible_mask 范围，并安静处理幂等写入（val == old_val，如开机时 gameopt 写入 0xf0/0x0）。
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
	# 内置 6.18 HMBird II 开机拉起（ctl.start oplusHmbirdBpfManager）、官方 gameopt-service 兼容
	# （topapp_boost_tbl、perf_mode_req、无交集 prefer_cpu 保护、带 owner 校验的 scx_entity_pool 及
	# dup_task_struct 父进程保护）以及免模块 game_pid 自动挂载（/proc/sys/hmbird_II/auto_attach：
	# 0=关闭/仅官方，1=自动+管线桥接[默认]，2=强制）。同时修复 hmbird_kfunc.c 中 hb_bpf_cpuperf_set()
	# 跨 CPU 调用 rq_clock() 触发的 WARN_ON_ONCE。
	python3 -I - "$HB/hmbird_dfx.c" "$HB/hmbird_op16_compat.c" "$HB/hmbird_kfunc.c" "$HB/hmbird_common.h" "$HB/hmbird_II/hmbird_II.c" <<'PY'
import sys

dfx_p, compat_p, kfunc_p, common_p, hb2_p = sys.argv[1:6]

cm = open(common_p).read()
cm_struct_old = "struct scx_entity {\n\tunsigned long sched_prop;\n"
cm_struct_new = "struct scx_entity {\n\tstruct task_struct *owner;\n\tunsigned long sched_prop;\n"
assert cm.count(cm_struct_old) == 1, "hmbird_common.h: scx_entity anchor"
cm = cm.replace(cm_struct_old, cm_struct_new, 1)
cm_decl_old = "extern struct scx_entity *get_oplus_ext_entity(struct task_struct *p);\n"
cm_decl_new = (
    "extern struct scx_entity *get_oplus_ext_entity(struct task_struct *p);\n"
    "extern struct scx_entity *get_oplus_ext_entity_ro(struct task_struct *p);\n"
)
assert cm.count(cm_decl_old) == 1, "hmbird_common.h: decl anchor"
cm = cm.replace(cm_decl_old, cm_decl_new, 1)
open(common_p, "w").write(cm)

hb2 = open(hb2_p).read()
hb2_old = (
    "\tif (!tsk || !orig)\n"
    "\t\treturn;\n"
    "\n"
    "\tscx = get_oplus_ext_entity(tsk);\n"
    "\torig_scx = get_oplus_ext_entity(orig);\n"
    "\tif (!scx || !orig_scx)\n"
    "\t\treturn;\n"
)
hb2_new = (
    "\t/* dup_task_struct runs before alloc_pid(): tsk->pid == orig->pid, so a PID-indexed\n"
    "\t * scx_entity_pool maps tsk and orig to the same slot; never wipe the parent's state. */\n"
    "\tif (!tsk || !orig || tsk->pid == orig->pid)\n"
    "\t\treturn;\n"
    "\n"
    "\tscx = get_oplus_ext_entity(tsk);\n"
    "\torig_scx = get_oplus_ext_entity(orig);\n"
    "\tif (!scx || !orig_scx || scx == orig_scx)\n"
    "\t\treturn;\n"
)
assert hb2.count(hb2_old) == 1, "hmbird_II.c: dup_task_struct anchor"
hb2 = hb2.replace(hb2_old, hb2_new, 1)
open(hb2_p, "w").write(hb2)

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
kf = kf.replace(kf_old, kf_new, 1)

prop_old = (
    "__bpf_kfunc u64 hb_bpf_task_sched_prop(struct task_struct *p)\n"
    "{\n"
    "\tstruct scx_entity *scx = get_oplus_ext_entity(p);\n"
    "\tif (unlikely(!scx))\n"
    "\t\treturn 0;\n"
    "\treturn scx->sched_prop;\n"
    "}\n"
)
prop_new = (
    "__bpf_kfunc u64 hb_bpf_task_sched_prop(struct task_struct *p)\n"
    "{\n"
    "\tstruct scx_entity *scx = get_oplus_ext_entity_ro(p);\n"
    "\tu64 prop;\n"
    "\n"
    "\tif (unlikely(!scx))\n"
    "\t\treturn 0;\n"
    "\tprop = READ_ONCE(scx->sched_prop);\n"
    "\t/* ColorOS 16 hmbird_II_select_cpu ANDs prefer_cpu into env->allowed_mask in place;\n"
    "\t * a disjoint prefer_cpu zeroes allowed_mask and returns NR_CPUS (32) -> runtime error. */\n"
    "\tif (prop & HMBIRD_SCHED_PROP_PREFER_CPU_SET) {\n"
    "\t\tunsigned long prefer = (prop & HMBIRD_SCHED_PROP_PREFER_CPU_MASK) >>\n"
    "\t\t\t\t       HMBIRD_SCHED_PROP_PREFER_CPU_SHIFT;\n"
    "\t\tunsigned long allowed = cpumask_bits(p->cpus_ptr)[0] &\n"
    "\t\t\t\t\tcpumask_bits(cpu_active_mask)[0];\n"
    "\t\tif (!(prefer & allowed))\n"
    "\t\t\tprop &= ~(HMBIRD_SCHED_PROP_PREFER_CPU_SET |\n"
    "\t\t\t\t  HMBIRD_SCHED_PROP_PREFER_CPU_MASK);\n"
    "\t}\n"
    "\treturn prop;\n"
    "}\n"
)
assert kf.count(prop_old) == 1, "hmbird_kfunc.c: task_sched_prop anchor"
kf = kf.replace(prop_old, prop_new, 1)
open(kfunc_p, "w").write(kf)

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

pool_old = (
    "static struct scx_entity *scx_entity_pool;\n"
    "\n"
    "struct scx_entity *get_oplus_ext_entity(struct task_struct *p)\n"
    "{\n"
    "\tif (unlikely(!p || !scx_entity_pool))\n"
    "\t\treturn NULL;\n"
    "\treturn &scx_entity_pool[(unsigned int)p->pid & (SCX_ENTITY_SLOTS - 1)];\n"
    "}\n"
)
pool_new = (
    "static struct scx_entity *scx_entity_pool;\n"
    "static DEFINE_RAW_SPINLOCK(scx_entity_lock);\n"
    "\n"
    "struct scx_entity *get_oplus_ext_entity_ro(struct task_struct *p)\n"
    "{\n"
    "\tstruct scx_entity *scx;\n"
    "\n"
    "\tif (unlikely(!p || !scx_entity_pool))\n"
    "\t\treturn NULL;\n"
    "\tscx = &scx_entity_pool[(unsigned int)p->pid & (SCX_ENTITY_SLOTS - 1)];\n"
    "\tif (smp_load_acquire(&scx->owner) != p)\n"
    "\t\treturn NULL;\n"
    "\treturn scx;\n"
    "}\n"
    "\n"
    "struct scx_entity *get_oplus_ext_entity(struct task_struct *p)\n"
    "{\n"
    "\tstruct scx_entity *scx;\n"
    "\n"
    "\tif (unlikely(!p || !scx_entity_pool))\n"
    "\t\treturn NULL;\n"
    "\tscx = &scx_entity_pool[(unsigned int)p->pid & (SCX_ENTITY_SLOTS - 1)];\n"
    "\tif (unlikely(smp_load_acquire(&scx->owner) != p)) {\n"
    "\t\tunsigned long flags;\n"
    "\n"
    "\t\traw_spin_lock_irqsave(&scx_entity_lock, flags);\n"
    "\t\tif (scx->owner != p) {\n"
    "\t\t\tWRITE_ONCE(scx->sched_prop, 0);\n"
    "\t\t\tscx->need_back = false;\n"
    "\t\t\tscx->scx_user_ptr_flag = false;\n"
    "\t\t\tscx->stage = 0;\n"
    "\t\t\tscx->pipeline = 0;\n"
    "\t\t\tsmp_store_release(&scx->owner, p);\n"
    "\t\t}\n"
    "\t\traw_spin_unlock_irqrestore(&scx_entity_lock, flags);\n"
    "\t}\n"
    "\treturn scx;\n"
    "}\n"
)
assert t.count(pool_old) == 1, "hmbird_op16_compat.c: scx_entity_pool anchor"
t = t.replace(pool_old, pool_new, 1)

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
\t\t.mode = 0644,
\t\t.proc_handler = hb_auto_attach_handler,
\t\t.extra1 = SYSCTL_ZERO,
\t\t.extra2 = SYSCTL_TWO,
\t},
\t{
\t\t.procname = "topapp_boost",
\t\t.data = &hb_topapp_boost,
\t\t.maxlen = sizeof(unsigned int),
\t\t.mode = 0666,
\t\t.proc_handler = proc_douintvec_minmax,
\t\t.extra1 = SYSCTL_ZERO,
\t\t.extra2 = SYSCTL_ONE,
\t},
\t{
\t\t.procname = "perf_mode_req",
\t\t.data = hb_perf_mode_req,
\t\t.maxlen = sizeof(hb_perf_mode_req),
\t\t.mode = 0666,
\t\t.proc_handler = proc_dostring,
\t},"""
assert t.count(table_anchor) == 1, "hmbird_op16_compat.c: table anchor"

auto_code = r'''
#define HB_PROP_MSG_SETPROP2 0x00020001U
#define HB_CMD_ATTACH        0x20000000U
#define HB_CMD_DETACH        0x10000000U

static unsigned int hb_auto_attach = 1;
static unsigned int hb_topapp_boost = 1;
static char hb_perf_mode_req[64] = "0 0 0";
static DEFINE_MUTEX(hb_auto_lock);
static bool hb_auto_attached;
static char hb_attached_pkg[40];
static int hb_boot_retries;
static struct delayed_work hb_boot_start_work;
static struct delayed_work hb_auto_work;

static inline void hb_clear_task_sched_prop(struct task_struct *p)
{
	struct scx_entity *scx;
	unsigned long flags;

	if (unlikely(!p || !scx_entity_pool))
		return;
	scx = &scx_entity_pool[(unsigned int)p->pid & (SCX_ENTITY_SLOTS - 1)];
	if (likely(READ_ONCE(scx->owner) != p))
		return;
	raw_spin_lock_irqsave(&scx_entity_lock, flags);
	if (scx->owner == p) {
		WRITE_ONCE(scx->sched_prop, 0);
		scx->need_back = false;
		scx->scx_user_ptr_flag = false;
		scx->stage = 0;
		scx->pipeline = 0;
		smp_store_release(&scx->owner, NULL);
	}
	raw_spin_unlock_irqrestore(&scx_entity_lock, flags);
}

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
		pr_info("hmbird_op16: oplusHmbirdBpfManager running (pid=%d)\n",
			hmbird_get_manager_pid());
		return;
	}

	ret = hb_setprop_ctl_start_manager();
	pr_info("hmbird_op16: ctl.start oplusHmbirdBpfManager ret=%d (try %d)\n",
		ret, hb_boot_retries + 1);

	if (++hb_boot_retries < 30)
		queue_delayed_work(system_unbound_wq, &hb_boot_start_work, 2 * HZ);
}

#include "hmbird_auto.h"
'''

scx_anchor = "static struct ctl_table hb_op16_ii_table[] = {"
assert t.count(scx_anchor) == 1, "hmbird_op16_compat.c: table decl anchor"
t = t.replace(scx_anchor, auto_code + "\n" + scx_anchor, 1)
t = t.replace(table_anchor, table_new, 1)

topapp_old = (
    "__bpf_kfunc void hb_bpf_get_topapp_boost_tbl(int *nr, struct topapp_boost_ctl *tbl)\n"
    "{\n"
    "\tif (nr)\n"
    "\t\t*nr = 0;\n"
    "}\n"
)
topapp_new = (
    "__bpf_kfunc void hb_bpf_get_topapp_boost_tbl(int *nr, struct topapp_boost_ctl *tbl)\n"
    "{\n"
    "\tunsigned long possible = cpumask_bits(cpu_possible_mask)[0];\n"
    "\tunsigned long m0 = possible & 0xf0UL;\n"
    "\tunsigned long m1 = possible & 0xc0UL;\n"
    "\tint cnt = 0;\n"
    "\n"
    "\tif (!nr)\n"
    "\t\treturn;\n"
    "\tif (!READ_ONCE(hb_topapp_boost) || !tbl) {\n"
    "\t\t*nr = 0;\n"
    "\t\treturn;\n"
    "\t}\n"
    "\tif (m0) {\n"
    "\t\ttbl[cnt].demand = 350;\n"
    "\t\ttbl[cnt].cpu = (int)__ffs(m0);\n"
    "\t\tcpumask_clear(&tbl[cnt].cpus);\n"
    "\t\ttbl[cnt].cpus.bits[0] = m0;\n"
    "\t\tcnt++;\n"
    "\t}\n"
    "\tif (m1) {\n"
    "\t\ttbl[cnt].demand = 600;\n"
    "\t\ttbl[cnt].cpu = (int)__ffs(m1);\n"
    "\t\tcpumask_clear(&tbl[cnt].cpus);\n"
    "\t\ttbl[cnt].cpus.bits[0] = m1;\n"
    "\t\tcnt++;\n"
    "\t}\n"
    "\t*nr = cnt;\n"
    "}\n"
)
assert t.count(topapp_old) == 1, "hmbird_op16_compat.c: topapp_boost_tbl anchor"
t = t.replace(topapp_old, topapp_new, 1)

init_anchor = '\thb_op16_ii_hdr = register_sysctl("hmbird_II", hb_op16_ii_table);'
assert t.count(init_anchor) == 1
t = t.replace(init_anchor, (
    '\tINIT_DELAYED_WORK(&hb_boot_start_work, hb_boot_start_work_fn);\n'
    '\tINIT_DEFERRABLE_WORK(&hb_auto_work, hb_auto_work_fn);\n'
    '\tINIT_WORK(&hb_restore_masks_work, hb_restore_masks_work_fn);\n'
    '\tregister_trace_android_vh_scx_enabled(hb_scx_change, NULL);\n'
    '\tregister_trace_android_vh_scx_ops_enable_state(hb_scx_state_change, NULL);\n'
    '\tregister_trace_android_vh_scx_task_switch_finish(hb_scx_task_switch_finish, NULL);\n'
    '\tregister_trace_android_vh_scx_set_cpus_allowed(hb_scx_set_cpus_allowed, NULL);\n'
    '\tregister_trace_android_vh_switching_to_scx(hb_switching_to_scx, NULL);\n'
    '\tregister_trace_android_vh_sca_migrate_same(hb_sca_migrate_same, NULL);\n'
    '\tregister_trace_android_vh_dup_task_struct(hb_mask_dup_task, NULL);\n'
    '\tregister_trace_android_vh_free_task(hb_mask_free_task, NULL);\n'
    '\tqueue_delayed_work(system_unbound_wq, &hb_boot_start_work, 5 * HZ);\n'
    '\tif (hb_auto_attach)\n'
    '\t\tqueue_delayed_work(system_unbound_wq, &hb_auto_work, 12 * HZ);\n'
    + init_anchor
), 1)

exit_anchor = '\tvfree(scx_entity_pool);'
assert t.count(exit_anchor) == 1
t = t.replace(exit_anchor, (
    '\tunregister_trace_android_vh_free_task(hb_mask_free_task, NULL);\n'
    '\tunregister_trace_android_vh_dup_task_struct(hb_mask_dup_task, NULL);\n'
    '\tunregister_trace_android_vh_sca_migrate_same(hb_sca_migrate_same, NULL);\n'
    '\tunregister_trace_android_vh_switching_to_scx(hb_switching_to_scx, NULL);\n'
    '\tunregister_trace_android_vh_scx_set_cpus_allowed(hb_scx_set_cpus_allowed, NULL);\n'
    '\tunregister_trace_android_vh_scx_task_switch_finish(hb_scx_task_switch_finish, NULL);\n'
    '\tunregister_trace_android_vh_scx_ops_enable_state(hb_scx_state_change, NULL);\n'
    '\tunregister_trace_android_vh_scx_enabled(hb_scx_change, NULL);\n'
    '\ttracepoint_synchronize_unregister();\n'
    '\tcancel_delayed_work_sync(&hb_boot_start_work);\n'
    '\tcancel_delayed_work_sync(&hb_auto_work);\n'
    '\thb_mask_session_stop(true);\n'
    '\tflush_work(&hb_restore_masks_work);\n'
    + exit_anchor
), 1)

# A long-waiting runnable task may use a CPU rejected only by the plugin.
# The SCX core still enforces affinity and migration constraints.
veto = '\tif (__this_cpu_read(hb_disallow_flag))\n\t\t*disallow = true;'
assert t.count(veto) == 1
t = t.replace(veto, (
    '\tif (__this_cpu_read(hb_disallow_flag) &&\n'
    '\t    !hb_waited_too_long(READ_ONCE(p->scx.runnable_at)))\n'
    '\t\t*disallow = true;'
), 1)

open(compat_p, "w").write(t)
PY
	# 保留原 Kbuild 的目标文件列表，将其作者本地构建树的头文件路径替换为当前构建路径
	sed -i '/^ccflags-y/,$d' "$HB/Kbuild"
	echo "ccflags-y += -I\$(src) -I\$(src)/hmbird_II -I\$(src)/hmbird_CameraScene -I$CPU -I$CPU/sched/sched_assist -I$CPU/sched/frame_boost -I$W/walt -DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM=1 -DCONFIG_SCHED_WALT=1 $COPTS" >> "$HB/Kbuild"
	grep -q '^oplus_bsp_sched_ext-y' "$HB/Kbuild" || { echo "build_walt: src/hmbird's Kbuild has no object list"; exit 1; }
	if kmake "$HB" "$LOG/oplus_bsp_sched_ext.log" "$SYMS $W/walt/Module.symvers" && [ -f "$HB/oplus_bsp_sched_ext.ko" ]; then
		# 移除 build_vendor.sh 先前生成的 OnePlus 13 占位模块，由 HMBird II 接替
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

# sched-walt：按 modules.bzl 注册项提取目标文件列表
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
# sched-penalty：取自 OnePlus 13 自有源码，独立目录针对 WALT 头文件编译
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

# oplus_bsp_close_loop：优先复用 build_vendor.sh 预处理后的 OnePlus 13 副本（已完成 6.6 -> 6.18 适配），
# 否则回退到原始源码；将其中按 OnePlus 目录布局包含的 WALT 头文件路径重定向到当前 WALT 目录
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
