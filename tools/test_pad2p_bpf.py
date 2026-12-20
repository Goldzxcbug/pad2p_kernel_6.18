#!/usr/bin/env python3
"""Host regression test for Android's loader -> netd sequence on a prepared ACK tree.

Compile the actual OPD2413 sysctl and permission branches with simulated
credentials. This does not load programs, run a guest kernel or test Android.
"""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'src/common/kernel/bpf/syscall.c').read_text()


def section(start, end):
    first = source.index(start)
    return source[first:source.index(end, first)]


# Both the syscall LSM hook and the map-object hook must remain in the path.
dispatch = section('static int __sys_bpf(', 'case BPF_MAP_LOOKUP_ELEM:')
assert dispatch.index('security_bpf(') < dispatch.index('map_create(&attr')
create = section('static int map_create(', 'return bpf_token_create(attr);')
assert create.index('opd2413_netd_probe_map(attr)') < create.index('security_bpf_map_create(')
assert 'opd2413_netd' not in section('static int bpf_prog_load(', 'security_bpf_prog_load(')

test = r"""
#include <assert.h>
#include <errno.h>
#include <linux/bpf.h>
#include <linux/capability.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>
typedef unsigned int u32;
static int sysctl_unprivileged_bpf_disabled = 2, notified = -1;
static unsigned long long caps;
static u32 uid, sid_now = 42;
static bool lookup_error;
static const char *fake_comm = "netbpfload";
#define TASK_COMM_LEN 16
#define READ_ONCE(v) (v)
#define GLOBAL_ROOT_UID 0
#define current_euid() uid
#define uid_eq(a,b) ((a)==(b))
#define capable(c) (!!(caps & (1ULL << (c))))
#define bpf_token_capable(token,c) (capable(c) || capable(CAP_SYS_ADMIN))
#define security_cred_getsecid(cred,p) (*(p)=sid_now)
#define get_task_comm(dst,task) strcpy(dst,fake_comm)
#define pr_info_once(...) ((void)0)
#define unpriv_ebpf_notify(v) (notified=(v))
struct ctl_table { void *data; };
static int security_secctx_to_secid(const char *ctx, u32 len, u32 *sid)
{
    assert(len == strlen("u:r:netd:s0") && !strcmp(ctx,"u:r:netd:s0"));
    *sid = 42;
    return lookup_error ? -EINVAL : 0;
}
static int proc_dointvec_minmax(struct ctl_table *t, int write, void *p, size_t *n, loff_t *off)
{
    int *v = p;
    if (!write) *v = *(int *)t->data;
    else if (*v < 0 || *v > 2) return -EINVAL;
    else *(int *)t->data = *v;
    return 0;
}
"""
test += section('static int bpf_unpriv_handler(', 'static const struct ctl_table bpf_syscall_table')
test += section('static bool opd2413_netd_probe_map(', '#define BPF_MAP_CREATE_LAST_FIELD')
test += r"""
static int write_mode(int value)
{
    struct ctl_table t = { &sysctl_unprivileged_bpf_disabled };
    return bpf_unpriv_handler(&t, 1, &value, NULL, NULL);
}
static bool map_allowed(union bpf_attr *attr, bool token_flag, bool kernel)
{
    int unpriv_disabled;
    struct { bool is_kernel; } uattr = {kernel};
"""
test += section('unpriv_disabled = READ_ONCE(sysctl_unprivileged_bpf_disabled);',
                '/* check privileged map type permissions */')
test += r"""
    return true;
put_token:
    return false;
}
static bool prog_passes_unpriv_gate(void)
{
    bool bpf_cap = bpf_token_capable(NULL, CAP_BPF);
"""
test += section('if (sysctl_unprivileged_bpf_disabled && !bpf_cap)', 'if (attr->insn_cnt == 0')
test += r"""
    return true;
put_token:
    return false;
}
int main(void)
{
    /* libnetd_updatable.so e72cefc5, Android 16 BpfHandler::init() */
    union bpf_attr a = { .map_type=BPF_MAP_TYPE_ARRAY, .key_size=4,
                         .value_size=4, .max_entries=2 };
    assert(write_mode(0) == -EPERM);
    caps = 1ULL << CAP_SYS_ADMIN;
    assert(write_mode(0) == 0 && sysctl_unprivileged_bpf_disabled == 2);
    assert(notified == -1 && prog_passes_unpriv_gate());

    fake_comm = "Binder:netd";
    caps = 0x74ef; /* actual OPD2413 netd effective set */
    assert(map_allowed(&a, false, false));
    assert(!prog_passes_unpriv_gate());
    assert(!map_allowed(&a, true, false) && !map_allowed(&a, false, true));
    for (size_t i = 0; i < sizeof(a); i++) {
        union bpf_attr changed = a;
        ((unsigned char *)&changed)[i] ^= 1;
        assert(!map_allowed(&changed, false, false));
    }
    lookup_error = true;
    assert(!map_allowed(&a, false, false));
    lookup_error = false;
    fake_comm = "netd";
    sid_now = 0;
    assert(!map_allowed(&a, false, false));
    sid_now = 43;
    assert(!map_allowed(&a, false, false));
    sid_now = 42;
    uid = 10000;
    assert(!map_allowed(&a, false, false));
    uid = 0;
    caps &= ~(1ULL << CAP_NET_ADMIN);
    assert(!map_allowed(&a, false, false));
    caps = 0x2010c1; /* HMBird */
    assert(prog_passes_unpriv_gate() && map_allowed(&a, false, false));

    fake_comm = "sysctl";
    assert(write_mode(0) == 0 && notified == 0);
    assert(write_mode(1) == 0 && notified == 1);
    assert(write_mode(0) == -EPERM && write_mode(2) == -EPERM);
    caps = 0x74ef;
    assert(!map_allowed(&a, false, false) && !prog_passes_unpriv_gate());
    printf("PASS: loader, netd, %zu mutated attributes, identity, HMBird, lockdown\n", sizeof(a));
}
"""
with tempfile.TemporaryDirectory() as tmp:
    binary = Path(tmp) / 'check'
    subprocess.run(['cc', '-Wall', '-Werror', '-x', 'c', '-', '-o', binary],
                   input=test, text=True, check=True)
    subprocess.run([binary], check=True)
