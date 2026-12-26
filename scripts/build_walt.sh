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
HMBIRD=${OP13_HMBIRD:-0}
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
# OnePlus 16 原生 Linux 6.18 驱动适配至 SM8750，替代 OnePlus 13 原厂的 /proc 占位模块）。
# ColorOS 提供对应的 BPF 程序（OPD2413 上的 libhmbird_v1/v2），由管理服务在 6.12/6.18 内核上加载；
# 若未加载则模块保持空闲。其源码会引用上一级目录的 kernel/sched/sched.h 及 SoC 树的 trace-qcom-lpm.h，
# 故在 $W/kernel 建立软链接并添加 -I$S/drivers/cpuidle/governors 与 -mno-outline-atomics。
# 在 hmbird 模式下启用 CONFIG_SCHED_WALT 并使用上方匹配的 OnePlus 调度器头文件构建
hmbird() {
	HB=$W/oplus_bsp_sched_ext
	rm -rf "$HB"
	cp -r --reflink=auto "$ROOT/src/hmbird/vendor_ext/oplus_bsp_sched_ext" "$HB"
	cp "$ROOT/scripts/hmbird_auto.h" "$ROOT/scripts/hmbird_pad2p.c" "$HB/"
	ln -sfn "$C/kernel" "$W/kernel"
	python3 -I "$ROOT/scripts/vendor_fix618.py" "$HB"
	# 1. 修复 hmbird_II_sysctl.c 中的 cfg_cpus()（避免 u32/u64 高位未初始化、持自旋锁睡眠、越界掩码及幂等告警），
	#    并为 topapp_boost 提供 SM8750 默认 2 档表与 ColorOS 16 ("0"/"1") + ColorOS 17 ("2,256:4,512:7") 双格式兼容。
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
t = t.replace(old, new, 1)

topapp_helper_anchor = "static int cfg_topapp_boost("
topapp_helper = """static void hmbird_topapp_boost_set_default(void)
{
\tunsigned long possible = cpumask_bits(cpu_possible_mask)[0];
\tunsigned long m0 = possible & 0xf0UL;
\tunsigned long m1 = possible & 0xc0UL;
\tint cnt = 0;

\traw_spin_lock(&topapp_boost_lock);
\tif (m0) {
\t\ttopapp_boost_tbl[cnt].demand = 350;
\t\ttopapp_boost_tbl[cnt].cpu = (int)__ffs(m0);
\t\tcpumask_clear(&topapp_boost_tbl[cnt].cpus);
\t\ttopapp_boost_tbl[cnt].cpus.bits[0] = m0;
\t\tcnt++;
\t}
\tif (m1 && cnt < TOPAPP_BOOST_TBL_SIZE) {
\t\ttopapp_boost_tbl[cnt].demand = 600;
\t\ttopapp_boost_tbl[cnt].cpu = (int)__ffs(m1);
\t\tcpumask_clear(&topapp_boost_tbl[cnt].cpus);
\t\ttopapp_boost_tbl[cnt].cpus.bits[0] = m1;
\t\tcnt++;
\t}
\ttop_app_boost = cnt;
\traw_spin_unlock(&topapp_boost_lock);
}

"""
assert t.count(topapp_helper_anchor) == 1, "hmbird_II_sysctl.c: cfg_topapp_boost decl anchor"
t = t.replace(topapp_helper_anchor, topapp_helper + topapp_helper_anchor, 1)

topapp_write_old = """\t\ttop_app_boost = 0;
\t\tret = proc_dostring(&tmp, write, buffer, lenp, ppos);
\t\tif (ret) {
\t\t\tret = -EFAULT;
\t\t\tgoto unlock;
\t\t}
\t\tret = parse_topapp_boost_cfg_and_set(input);"""
topapp_write_new = """\t\tret = proc_dostring(&tmp, write, buffer, lenp, ppos);
\t\tif (ret) {
\t\t\tret = -EFAULT;
\t\t\tgoto unlock;
\t\t}
\t\t{
\t\t\tchar *trimmed = strim(input);

\t\t\tif (!strcmp(trimmed, "0")) {
\t\t\t\traw_spin_lock(&topapp_boost_lock);
\t\t\t\ttop_app_boost = 0;
\t\t\t\traw_spin_unlock(&topapp_boost_lock);
\t\t\t\tret = 0;
\t\t\t} else if (!strcmp(trimmed, "1")) {
\t\t\t\thmbird_topapp_boost_set_default();
\t\t\t\tret = 0;
\t\t\t} else {
\t\t\t\traw_spin_lock(&topapp_boost_lock);
\t\t\t\ttop_app_boost = 0;
\t\t\t\traw_spin_unlock(&topapp_boost_lock);
\t\t\t\tret = parse_topapp_boost_cfg_and_set(trimmed);
\t\t\t}
\t\t}"""
assert t.count(topapp_write_old) == 1, "hmbird_II_sysctl.c: cfg_topapp_boost write anchor"
t = t.replace(topapp_write_old, topapp_write_new, 1)

sysctl_init_anchor = '\thdr = register_sysctl("hmbird_II", hmbird_table);'
assert t.count(sysctl_init_anchor) == 1, "hmbird_II_sysctl.c: init anchor"
t = t.replace(sysctl_init_anchor, "\thmbird_topapp_boost_set_default();\n" + sysctl_init_anchor, 1)

open(p, "w").write(t)
PY
	# 2. OPD2413 (ColorOS 16) 独立适配：
	#    - hmbird_common.h / main.c：带 owner 校验与自旋锁保护的 scx_entity_pool（防 PID 复用踩坏状态），
	#      并在模块 init/exit 接入独立模块 hmbird_pad2p.c（auto_attach、perf_mode_req、开机拉起与管线桥接）
	#    - hmbird_II.c：dup_task_struct 父进程保护、由 hmbird_pad2p 统一接管精准 cpumask 放宽与安全异步恢复、
	#      android_vh_scx_task_can_run_on_handler 接入 100ms 饥饿救援 veto 放松
	#    - hmbird_kfunc.c：修复 hb_bpf_cpuperf_set() 跨 CPU rq_clock() WARN_ON_ONCE、
	#      hb_bpf_task_sched_prop() 使用只读查询与无交集 prefer_cpu 保护、
	#      保留 ColorOS 16 BPF 所需的 hb_bpf_task_sched_class 与 hb_bpf_locking_state_systrace_c 兼容 kfunc
	python3 -I - "$HB/hmbird_common.h" "$HB/main.c" "$HB/hmbird_II/hmbird_II.c" "$HB/hmbird_kfunc.c" <<'PY'
import sys

common_p, main_p, hb2_p, kfunc_p = sys.argv[1:5]

cm = open(common_p).read()
cm_struct_old = "struct scx_entity {\n\t/* for Hmbird II scene */\n\tunsigned long\t\t\tsched_prop;\n"
cm_struct_new = "struct scx_entity {\n\tstruct task_struct\t\t*owner;\n\t/* for Hmbird II scene */\n\tunsigned long\t\t\tsched_prop;\n"
assert cm.count(cm_struct_old) == 1, "hmbird_common.h: scx_entity anchor"
cm = cm.replace(cm_struct_old, cm_struct_new, 1)

cm_decl_old = "extern struct scx_entity *get_oplus_ext_entity(struct task_struct *p);\n"
cm_decl_new = (
    "extern struct scx_entity *get_oplus_ext_entity(struct task_struct *p);\n"
    "extern struct scx_entity *get_oplus_ext_entity_ro(struct task_struct *p);\n"
    "extern void hb_clear_task_sched_prop(struct task_struct *p);\n"
    "extern int hmbird_pad2p_init(void);\n"
    "extern void hmbird_pad2p_exit(void);\n"
    "extern bool hmbird_pad2p_waited_too_long(unsigned long runnable_at);\n"
)
assert cm.count(cm_decl_old) == 1, "hmbird_common.h: decl anchor"
cm = cm.replace(cm_decl_old, cm_decl_new, 1)
open(common_p, "w").write(cm)

mn = open(main_p).read()
pool_old = (
    "/* O(1) lockless scx_entity pool for OP13 oplus_task_struct compatibility */\n"
    "#define SCX_ENTITY_SLOTS 32768\n"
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
    "/* O(1) owner-checked scx_entity pool for OPD2413/OP13 oplus_task_struct compatibility */\n"
    "#define SCX_ENTITY_SLOTS 32768\n"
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
    "\t\t\tscx->scx_hmbird_user_affinity = 0;\n"
    "\t\t\tscx->scx_mask_flag = 0;\n"
    "\t\t\tscx->stage = 0;\n"
    "\t\t\tscx->pipeline = 0;\n"
    "\t\t\tsmp_store_release(&scx->owner, p);\n"
    "\t\t}\n"
    "\t\traw_spin_unlock_irqrestore(&scx_entity_lock, flags);\n"
    "\t}\n"
    "\treturn scx;\n"
    "}\n"
    "\n"
    "void hb_clear_task_sched_prop(struct task_struct *p)\n"
    "{\n"
    "\tstruct scx_entity *scx;\n"
    "\tunsigned long flags;\n"
    "\n"
    "\tif (unlikely(!p || !scx_entity_pool))\n"
    "\t\treturn;\n"
    "\tscx = &scx_entity_pool[(unsigned int)p->pid & (SCX_ENTITY_SLOTS - 1)];\n"
    "\tif (likely(READ_ONCE(scx->owner) != p))\n"
    "\t\treturn;\n"
    "\traw_spin_lock_irqsave(&scx_entity_lock, flags);\n"
    "\tif (scx->owner == p) {\n"
    "\t\tWRITE_ONCE(scx->sched_prop, 0);\n"
    "\t\tscx->scx_hmbird_user_affinity = 0;\n"
    "\t\tscx->scx_mask_flag = 0;\n"
    "\t\tscx->stage = 0;\n"
    "\t\tscx->pipeline = 0;\n"
    "\t\tsmp_store_release(&scx->owner, NULL);\n"
    "\t}\n"
    "\traw_spin_unlock_irqrestore(&scx_entity_lock, flags);\n"
    "}\n"
)
assert mn.count(pool_old) == 1, "main.c: scx_entity_pool anchor"
mn = mn.replace(pool_old, pool_new, 1)

mn_init_anchor = "\thmbird_minidump_init();\n"
assert mn.count(mn_init_anchor) == 1, "main.c: init anchor"
mn = mn.replace(mn_init_anchor, mn_init_anchor + "\thmbird_pad2p_init();\n", 1)

mn_exit_anchor = "\thmbird_common_sysctl_deinit();\n"
assert mn.count(mn_exit_anchor) == 1, "main.c: exit anchor"
mn = mn.replace(mn_exit_anchor, "\thmbird_pad2p_exit();\n" + mn_exit_anchor, 1)
open(main_p, "w").write(mn)

hb2 = open(hb2_p).read()
hb2_dup_old = (
    "\tif (!tsk || !orig)\n"
    "\t\treturn;\n"
    "\n"
    "\tscx = get_oplus_ext_entity(tsk);\n"
    "\torig_scx = get_oplus_ext_entity(orig);\n"
    "\tif (!scx || !orig_scx)\n"
    "\t\treturn;\n"
)
hb2_dup_new = (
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
assert hb2.count(hb2_dup_old) == 1, "hmbird_II.c: dup_task_struct anchor"
hb2 = hb2.replace(hb2_dup_old, hb2_dup_new, 1)

# Avoid unused-function warnings for native global-widen cpumask handlers superseded by hmbird_pad2p.c
for fn_sig in (
    "static void android_vh_switching_to_scx_handler(",
    "static void android_vh_scx_task_switch_finish_handler(",
    "static void trace_set_cpus_allowed_common(",
):
    assert hb2.count(fn_sig) == 1, f"hmbird_II.c: {fn_sig} anchor"
    hb2 = hb2.replace(fn_sig, fn_sig.replace("static void ", "static __maybe_unused void ", 1), 1)

for reg_line in (
    "\tregister_trace_android_vh_scx_task_switch_finish(android_vh_scx_task_switch_finish_handler, NULL);\n",
    "\tregister_trace_android_vh_scx_set_cpus_allowed(trace_set_cpus_allowed_common, NULL);\n",
    "\tregister_trace_android_vh_switching_to_scx(android_vh_switching_to_scx_handler, NULL);\n",
    "\tregister_trace_android_vh_sca_migrate_same(android_vh_sca_migrate_same_handler, NULL);\n",
):
    assert hb2.count(reg_line) == 1, f"hmbird_II.c: reg anchor {reg_line.strip()}"
    hb2 = hb2.replace(reg_line, "\t/* OPD2413: managed by hmbird_pad2p.c targeted cpumask widening/async restore */\n", 1)

veto_old = (
    "\tscx = get_oplus_ext_entity(p);\n"
    "\tif (!scx)\n"
    "\t\treturn;\n"
    "\tif (!(scx->scx_mask_flag & SCX_AFFINITY_FLAG_MASK) || cpumask_weight(p->cpus_ptr) == 1)\n"
    "\t\treturn;\n"
    "\ttrace_hmbird_task_can_run_on_rq(p, rq);\n"
    "\tif (test_and_clear_bit(SCX_DISALLOW_RUN_RQ, &scx->scx_mask_flag)) {\n"
    "\t\t\t*disallow = true;\n"
    "\t}\n"
)
veto_new = (
    "\tscx = get_oplus_ext_entity_ro(p);\n"
    "\tif (!scx)\n"
    "\t\treturn;\n"
    "\tif (!(scx->scx_mask_flag & SCX_AFFINITY_FLAG_MASK) || cpumask_weight(p->cpus_ptr) == 1)\n"
    "\t\treturn;\n"
    "\ttrace_hmbird_task_can_run_on_rq(p, rq);\n"
    "\tif (test_and_clear_bit(SCX_DISALLOW_RUN_RQ, &scx->scx_mask_flag) &&\n"
    "\t    !hmbird_pad2p_waited_too_long(READ_ONCE(p->scx.runnable_at))) {\n"
    "\t\t*disallow = true;\n"
    "\t}\n"
)
assert hb2.count(veto_old) == 1, "hmbird_II.c: task_can_run_on veto anchor"
hb2 = hb2.replace(veto_old, veto_new, 1)
open(hb2_p, "w").write(hb2)

kf = open(kfunc_p).read()
kf_old = (
    "\trcu_read_lock_sched_notrace();\n"
    "\tcpufreq_update_util(rq, flags);\n"
    "\trcu_read_unlock_sched_notrace();\n"
)
kf_new = (
    "\trcu_read_lock_sched_notrace();\n"
    "\t{\n"
    "\t\tstruct update_util_data *data = rcu_dereference_sched(\n"
    "\t\t\t*per_cpu_ptr(&cpufreq_update_util_data, cpu));\n"
    "\t\tif (data)\n"
    "\t\t\tdata->func(data, READ_ONCE(rq->clock), flags);\n"
    "\t}\n"
    "\trcu_read_unlock_sched_notrace();\n"
)
assert kf.count(kf_old) == 1, "hmbird_kfunc.c: cpuperf_set anchor"
kf = kf.replace(kf_old, kf_new, 1)

prop_old = (
    "__bpf_kfunc u64 hb_bpf_task_sched_prop(struct task_struct *p)\n"
    "{\n"
    "\treturn hmbird_get_sched_prop(p);\n"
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

# Keep ColorOS 16 BPF backward-compatible kfuncs (removed in OP16 97fb73f) with exact legacy enum values:
# UNKNOWN=0, STOP=1, DL=2, RT=3, FAIR=4, EXT=5, IDLE=6.
prio_anchor = (
    "__bpf_kfunc int hb_bpf_task_prio_type(struct task_struct *p)\n"
    "{\n"
    "\treturn task_prio_type(p);\n"
    "}\n"
)
legacy_kfuncs = prio_anchor + """
__bpf_kfunc void hb_bpf_locking_state_systrace_c(unsigned int cpu, struct task_struct *p)
{
\tif (!locking_protect_enable())
\t\treturn;
\tlocking_state_systrace_c(cpu, p);
}

__bpf_kfunc int hb_bpf_task_sched_class(struct task_struct *p)
{
\textern struct sched_class *addr_ext_sched_class;
\textern struct sched_class *addr_stop_sched_class;
\textern struct sched_class *addr_dl_sched_class;
\textern struct sched_class *addr_rt_sched_class;
\textern struct sched_class *addr_fair_sched_class;

\tif (addr_ext_sched_class && p->sched_class == addr_ext_sched_class)
\t\treturn 5; /* legacy TASK_EXT_CLASS */
\telse if (addr_stop_sched_class && p->sched_class == addr_stop_sched_class)
\t\treturn 1; /* TASK_STOP_CLASS */
\telse if (addr_dl_sched_class && p->sched_class == addr_dl_sched_class)
\t\treturn 2; /* TASK_DL_CLASS */
\telse if (addr_rt_sched_class && p->sched_class == addr_rt_sched_class)
\t\treturn 3; /* TASK_RT_CLASS */
\telse if (addr_fair_sched_class && p->sched_class == addr_fair_sched_class)
\t\treturn 4; /* TASK_FAIR_CLASS */
\telse if (is_idle_task(p))
\t\treturn 6; /* legacy TASK_IDLE_CLASS */
\treturn 0; /* TASK_UNKNOWN_CLASS */
}
"""
assert kf.count(prio_anchor) == 1, "hmbird_kfunc.c: task_prio_type anchor"
kf = kf.replace(prio_anchor, legacy_kfuncs, 1)

btf_anchor = "BTF_ID_FLAGS(func, hb_bpf_task_prio_type);\n"
btf_add = (
    "BTF_ID_FLAGS(func, hb_bpf_task_prio_type);\n"
    "BTF_ID_FLAGS(func, hb_bpf_task_sched_class);\n"
    "BTF_ID_FLAGS(func, hb_bpf_locking_state_systrace_c);\n"
)
assert kf.count(btf_anchor) == 1, "hmbird_kfunc.c: BTF task_prio_type anchor"
kf = kf.replace(btf_anchor, btf_add, 1)

open(kfunc_p, "w").write(kf)
PY
	# 保留原 Kbuild 的目标文件列表并加入 hmbird_pad2p.o；替换为当前构建树的头文件路径与编译选项
	python3 -I - "$HB/Kbuild" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
anchor = "\thmbird_CameraScene/wake_boost.o\n"
assert t.count(anchor) == 1, "Kbuild: wake_boost.o anchor"
t = t.replace(anchor, "\thmbird_CameraScene/wake_boost.o \\\n\thmbird_pad2p.o\n", 1)
open(p, "w").write(t)
PY
	sed -i '/^ccflags-y/,$d' "$HB/Kbuild"
	echo "ccflags-y += -I\$(src) -I\$(src)/hmbird_II -I\$(src)/hmbird_CameraScene -I$CPU -I$CPU/sched/sched_assist -I$CPU/sched/frame_boost -I$W/walt -I$S/drivers/cpuidle/governors -DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM=1 -DCONFIG_SCHED_WALT=1 -mno-outline-atomics -Wno-error=missing-prototypes $COPTS" >> "$HB/Kbuild"
	grep -q '^oplus_bsp_sched_ext-y' "$HB/Kbuild" || { echo "build_walt: src/hmbird's Kbuild has no object list"; exit 1; }
	if kmake "$HB" "$LOG/oplus_bsp_sched_ext.log" "$SYMS $W/walt/Module.symvers" && [ -f "$HB/oplus_bsp_sched_ext.ko" ]; then
		# 移除 build_vendor.sh 先前生成的 OnePlus 13 占位模块，由 HMBird II 接替
		rm -f "$ROOT/out/vendormods/oplus_bsp_sched_ext.ko"
		sed -i '/^oplus_bsp_sched_ext$/d' "$ROOT/out/vendormods.list" 2> /dev/null || true
		cp "$HB/oplus_bsp_sched_ext.ko" "$OUTM/"
		grep -qxF oplus_bsp_sched_ext "$ROOT/out/waltmods.list" ||
			echo oplus_bsp_sched_ext >> "$ROOT/out/waltmods.list"
		echo "build_walt: oplus_bsp_sched_ext: built (HMBird II OP16, $(git -C "$ROOT/src/hmbird" rev-parse --short HEAD))"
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
