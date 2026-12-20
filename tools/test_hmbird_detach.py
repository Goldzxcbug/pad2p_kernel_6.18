#!/usr/bin/env python3
"""Exercise the actual vendor callbacks with the 6.18 sched_ext hook order."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HB = 'hmbird_II/hmbird_II.c'
core = (ROOT / 'src/common/kernel/sched/ext.c').read_text()
disable = core[core.index('static void scx_root_disable('):core.index('static bool scx_claim_exit(')]
# The completion hook must be after task migration, before the final state.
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
static inline int atomic_cmpxchg(atomic_t *p, int old, int new_value)
{
    atomic_compare_exchange_strong(p, &old, new_value);
    return old;
}
struct cpumask { unsigned long bits[1]; };
static int warnings, bad_exits, qos;
#define pr_warn(...) (++warnings)
#define pr_info(...) ((void)0)
#define HMBIRD_DISABLED 0
#define HMBIRD_ENABLED 5
#define HMBIRD_DISABLED_WITHOUT_ING 7
#define sw_update(ok, end, reason) do { if (!(ok) && (end)==HMBIRD_DISABLED_WITHOUT_ING) ++bad_exits; } while (0)
#define FREQ_QOS_MAX_DEFAULT_VALUE 1
#define FREQ_QOS_MIN_DEFAULT_VALUE 0
#define hmbird_qos_request_min(mask, value) ((void)(mask), qos=(value))
#define unlikely(x) 0
#define hmbird_state_systrace_c() ((void)0)
#define MAX_STATE 10
static int scx2hmbird_state[MAX_STATE];
static atomic_t hb_ops_enable_state_var = 3, __hb_ops_enabled;
"""
cases = r"""
#define state(s) android_vh_scx_ops_enable_state(NULL, SCX_OPS_##s)
#define active(v) android_vh_scx_enabled(NULL, v)
#define expect(n) assert(warnings == (n) && bad_exits == (n))
int main(void)
{
    for (int i = 0; i < 1000; i++) {
        state(ENABLING);
        active(1);
        assert(hb_ops_enable_state_var == SCX_OPS_ENABLING);
        state(ENABLED);
        assert(__hb_ops_enabled && !qos);
        state(DISABLING);
        assert(hb_ops_enable_state_var == SCX_OPS_DISABLING && qos);
        active(0);
        assert(!__hb_ops_enabled);
        if (!BASELINE)
            assert(hb_ops_enable_state_var == SCX_OPS_DISABLING_SWITCH);
        state(DISABLED);
        assert(!qos && hb_ops_enable_state_var == SCX_OPS_DISABLED);
        if (BASELINE) { expect(1); return 0; }
        expect(0);
    }
    /* Initialization failed before scx_enabled(1). */
    state(ENABLING); state(DISABLING); active(0); state(DISABLED);
    expect(0);
    /* Missing start, missing completion, and a late callback. */
    state(ENABLING); active(1); state(ENABLED); active(0);
    assert(hb_ops_enable_state_var == SCX_OPS_ENABLED);
    state(DISABLED); expect(1);
    state(ENABLING); active(1); state(ENABLED); state(DISABLING);
    state(DISABLED); expect(2);
    active(0);
    assert(hb_ops_enable_state_var == SCX_OPS_DISABLED);
    return 0;
}
"""


def run(source, baseline):
    for hook in ('scx_enabled', 'scx_ops_enable_state'):
        assert f'register_trace_android_vh_{hook}(android_vh_{hook}, NULL)' in source
    enum = source[source.index('enum scx_ops_enable_state {'):source.index('extern enum hmbird_switch_reason_type')]
    start = source.index('static void android_vh_scx_ops_enable_state(')
    callbacks = source[start:source.index('#ifdef CONFIG_OPLUS_SYSTEM_KERNEL_QCOM', start)]
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / 'detach'
        subprocess.run(['cc', '-std=c11', '-Werror', f'-DBASELINE={int(baseline)}',
                        '-x', 'c', '-', '-o', exe], input=stubs + enum + callbacks + cases,
                       text=True, check=True)
        subprocess.run([exe], check=True)


if __name__ == '__main__':
    run((ROOT / 'src/hmbird/vendor_ext/oplus_bsp_sched_ext' / HB).read_text(), True)
    print('Baseline reproduced the detach warning')
    run((ROOT / 'out/walt/oplus_bsp_sched_ext' / HB).read_text(), False)
    print('PASS 1000 detach cycles, failed init, missing and late notifications')
