#!/usr/bin/env python3
"""按 6.18 sched_ext 钩子调用顺序验证 OnePlus 16 原生 6.18 驱动的四态机回调逻辑。"""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HB = 'hmbird_II/hmbird_II.c'
core = (ROOT / 'src/common/kernel/sched/ext.c').read_text()
disable = core[core.index('static void scx_root_disable('):core.index('static bool scx_claim_exit(')]
# 完成通知钩子必须位于任务迁移之后、最终状态切换之前。
pos = 0
for item in ('trace_android_vh_scx_ops_enable_state(SCX_DISABLING);',
             'scx_task_iter_stop(&sti);', 'static_branch_disable(&__scx_enabled);',
             'trace_android_vh_scx_enabled(0);', 'trace_android_vh_scx_ops_enable_state(SCX_DISABLED);'):
    pos = disable.index(item, pos) + len(item)

stubs = r"""
#include <assert.h>
#include <stddef.h>
#include <stdatomic.h>
typedef _Atomic int atomic_t;
#define atomic_read atomic_load
#define atomic_xchg atomic_exchange
static int warnings, sw_events, dl_rescues, helper_clears;
#define pr_warn(...) (++warnings)
#define pr_info(...) ((void)0)
#define HMBIRD_DISABLED 0
#define HMBIRD_ENABLED 5
#define HMBIRD_SWITCH_NORMAL 0
#define HMBIRD_DEBUG_SYSTRACE 2
#define HB_SCX_HELPER_SCHED_EXT 0
static unsigned int hmbird_debug;
#define sw_update(ok, end, reason) do { assert((ok) == 1); ++sw_events; (void)(end); (void)(reason); } while (0)
#define hmbird_rescue_all_dl_servers() (++dl_rescues)
#define hb_scx_helper_slot_clear(x) do { (void)(x); ++helper_clears; } while (0)
#define unlikely(x) (x)
#define hmbird_state_systrace_c() ((void)0)
#define MAX_STATE 10
static const int scx2hmbird_state[MAX_STATE] = {1, 4, 2, 0, 3, 5, 6, 7, 8, 9};
static atomic_t hb_ops_enable_state_var = 3, __hb_ops_enabled;
"""
cases = r"""
#define state(s) android_vh_scx_ops_enable_state(NULL, SCX_OPS_##s)
#define active(v) android_vh_scx_enabled(NULL, v)
int main(void)
{
    for (int i = 0; i < 1000; i++) {
        state(ENABLING);
        active(1);
        assert(hb_ops_enable_state_var == SCX_OPS_ENABLING && __hb_ops_enabled == 1);
        state(ENABLED);
        assert(hb_ops_enable_state_var == SCX_OPS_ENABLED);
        state(DISABLING);
        assert(hb_ops_enable_state_var == SCX_OPS_DISABLING);
        active(0);
        assert(__hb_ops_enabled == 0);
        state(DISABLED);
        assert(hb_ops_enable_state_var == SCX_OPS_DISABLED);
    }
    assert(warnings == 0 && dl_rescues == 1000 && helper_clears == 1000 && sw_events == 6000);
    /* Initialization failed before scx_enabled(1). */
    state(ENABLING); state(DISABLING); active(0); state(DISABLED);
    assert(warnings == 0 && dl_rescues == 1001 && helper_clears == 1001 && hb_ops_enable_state_var == SCX_OPS_DISABLED);
    return 0;
}
"""


def run(source):
    for hook in ('scx_enabled', 'scx_ops_enable_state'):
        assert f'register_trace_android_vh_{hook}(android_vh_{hook}, NULL)' in source
    enum = source[source.index('enum scx_ops_enable_state {'):source.index('extern enum hmbird_switch_reason_type')]
    start = source.index('static void android_vh_scx_ops_enable_state(')
    callbacks = source[start:source.index('static inline bool move_entity(', start)]
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / 'detach'
        subprocess.run(['cc', '-std=c11', '-Werror', '-x', 'c', '-', '-o', exe],
                       input=stubs + enum + callbacks + cases, text=True, check=True)
        subprocess.run([exe], check=True)


if __name__ == '__main__':
    run((ROOT / 'src/hmbird/vendor_ext/oplus_bsp_sched_ext' / HB).read_text())
    run((ROOT / 'out/walt/oplus_bsp_sched_ext' / HB).read_text())
    print('PASS OP16 native 6.18 4-state detach lifecycle (1000 cycles + failed init, 0 warnings)')
