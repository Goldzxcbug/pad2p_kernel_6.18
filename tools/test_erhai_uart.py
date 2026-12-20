#!/usr/bin/env python3
"""Exercise the prepared Erhai UART quirk and ACK argument parser with simulated OF nodes."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ACK = ROOT / "src/common"
source = (ACK / "drivers/soc/qcom/erhai-uart.c").read_text()
cmdline = (ACK / "lib/cmdline.c").read_text()
assert "postcore_initcall(erhai_disable_unused_uart)" in source
assert "arch_initcall_sync(of_platform_default_populate_init)" in (ACK / "drivers/of/platform.c").read_text()
assert "initcall_blacklist=qcom_geni_serial_init " in (ROOT / "scripts/build_bootimg.sh").read_text()


def function(signature):
    start = cmdline.index(signature)
    return cmdline[start:cmdline.index("\n}", start) + 2]


stubs = r"""
#include <assert.h>
#include <ctype.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#define __init
#define __free(x) __attribute__((cleanup(release)))
#define kstrdup(s,gfp) strdup(s)
#define IS_ENABLED(x) 1
#define pr_warn(...) ((void)0)
#define pr_info(...) ((void)0)
static void release(char **p) { free(*p); }
static char *skip_spaces(char *s) { while (isspace((unsigned char)*s)) s++; return s; }

struct property { char *name; void *value; int length; };
struct device_node { int id; };
static struct device_node uart, root, *of_root = &root;
static const char *saved_command_line, *model = "Qualcomm Technologies, Inc. Sun MTP,erhai-O DVT";
static bool sun = true, debug = true, present = true, available = true;
static int refs, updates, error;
static bool of_machine_is_compatible(const char *s) { return sun && !strcmp(s,"qcom,sun"); }
static int of_property_read_string(struct device_node *np, const char *key, const char **out)
{
    assert(np == of_root && !strcmp(key,"model"));
    *out = model;
    return model ? 0 : -1;
}
static struct device_node *of_find_node_by_path(const char *p)
{
    assert(!strcmp(p, "/soc/qcom,qupv3_1_geni_se@ac0000/qcom,qup_uart@a9c000"));
    if (!present) return NULL;
    refs++;
    return &uart;
}
static int of_alias_get_id(struct device_node *np, const char *stem)
{
    assert(!strcmp(stem, "serial"));
    return np->id;
}
static bool of_device_is_available(struct device_node *np) { return available; }
static bool of_device_is_compatible(struct device_node *np, const char *s)
{
    return debug && !strcmp(s,"qcom,geni-debug-uart");
}
static int of_update_property(struct device_node *np, struct property *p)
{
    assert(np == &uart && !strcmp(p->name,"status"));
    assert(!strcmp(p->value,"disabled") && p->length == sizeof("disabled"));
    updates++;
    return error;
}
static void of_node_put(struct device_node *np) { assert(np == &uart); refs--; }
"""

cases = r"""
static void check(const char *args, int expected)
{
    updates = 0;
    saved_command_line = args;
    assert(erhai_disable_unused_uart() == (expected ? error : 0));
    assert(!refs && updates == expected);
}
int main(void)
{
    const char *boot = "console=ttynull initcall_blacklist=qcom_geni_serial_init panic=5";
    check(boot, 1);
    check("initcall_blacklist=a,qcom_geni_serial_init,b", 1);
    check("initcall_blacklist=a initcall_blacklist=qcom_geni_serial_init", 1);
    check("console=ttynull", 0);
    check("initcall_blacklist=qcom_geni_serial_init_other", 0);
    check("other_initcall_blacklist=qcom_geni_serial_init", 0);
    check("console=ttynull -- initcall_blacklist=qcom_geni_serial_init", 0);
    sun = false; check(boot, 0); sun = true;
    present = false; check(boot, 0); present = true;
    debug = false; check(boot, 0); debug = true;
    available = false; check(boot, 0); available = true;
    uart.id = 1; check(boot, 0); uart.id = 0;
    error = -22; check(boot, 1);
    model = "Qualcomm Technologies, Inc. Sun MTP"; check(boot, 0);
    model = NULL; check(boot, 0);
    return 0;
}
"""

code = "\n".join([stubs, function("bool parse_option_str("), function("char *next_arg("),
                  source[source.index("static bool __init"):source.index("postcore_initcall(")], cases])
with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / "test"
    subprocess.run(["cc", "-std=gnu11", "-O2", "-Wall", "-Werror", "-x", "c", "-", "-o", exe],
                   input=code, text=True, check=True)
    subprocess.run([exe], check=True)
print("PASS Erhai board, disabled driver, serial0, debug compatibility and error paths")
