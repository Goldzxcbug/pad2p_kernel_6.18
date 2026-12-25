#!/usr/bin/env python3
"""soc_select.py: 筛选 OnePlus 13 需从 SoC 仓库构建的模块。

  select <soc> <evaluated .config> <kernel .config> <stock dir> <gki modules dir> <drop file>
      选出注册表中满足以下条件的模块：对应 .ko 被原厂清单加载（第一阶段、vendor_dlkm、system_dlkm）
      且在求值后的配置中启用——剔除内核本体已构建的模块（其配置项已在内核 .config 中启用，或存在同名
      .ko，如 zram、zsmalloc、DRM 显示辅助模块等），以及已放弃（dropped）模块及其依赖者
  wantopts <soc> <stock dir> <gki modules dir>
      输出原厂清单加载但内核未构建的注册表模块对应的配置项——用于在 sun_perf 基础上置为 m
      （sun_perf 默认关闭了其中约 25 项）
  forced <soc> <options file>
      列出给定配置项文件（"CONFIG_X=m" 行）对应的模块：注册表名、制表符、.ko 名
  owners <soc> <build log>
      找出编译日志中触发编译错误或被 modpost 拒绝的注册表模块名

若全量构建 sun_perf 启用的所有模块，会引入本机从不加载的模块（virtio、SD 卡、内核自有辅助模块副本），
且任意一处编译错误都会阻断全部模块的 modpost。
"""

import os
import re
import sys


def registry(soc):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ref_8550", "kernel-6.18"))
    import k618_soc_kbuild as kb  # 复用参考仓的高通 modules.bzl 解析器
    return kb, kb.load_registry(soc)


def canon(name):
    return os.path.basename(name.strip()).removesuffix(".ko").replace("-", "_")


def select(soc, evaluated, kernel, stock, gki, drop_file):
    kb, mods = registry(soc)
    cfg = kb.read_config(evaluated)
    kcfg = kb.read_config(kernel)
    by_name = {m["name"]: m for m in mods.values()}
    wanted = set()
    for lst in ("first_stage.load", "vendor_dlkm.load", "system_dlkm.load"):
        wanted |= {canon(line) for line in open(os.path.join(stock, lst)) if line.strip()}
    own = set()
    for dp, _dn, fns in os.walk(gki):
        own |= {canon(f) for f in fns if f.endswith(".ko")}
    dropped = set()
    if os.path.exists(drop_file):
        dropped = {line.strip() for line in open(drop_file) if line.strip()}

    def enabled(m):
        return kb.enabled(cfg, m["config"])

    def closure(name, seen):
        for d in by_name[name]["deps"]:
            if d in by_name and enabled(by_name[d]) and d not in seen:
                seen.add(d)
                closure(d, seen)
        return seen

    out = []
    for name, m in sorted(by_name.items()):
        k = canon(m["out"])
        if k not in wanted or k in own or not enabled(m) or name in dropped:
            continue
        if m["config"] and kcfg.get(m["config"], "n") in ("y", "m"):
            continue
        if closure(name, set()) & dropped:
            continue
        out.append(name)
    print("\n".join(out))
    print(f"soc_select: {len(out)} modules (of {len(by_name)} in the registry)", file=sys.stderr)
    return 0


def wantopts(soc, stock, gki):
    _kb, mods = registry(soc)
    wanted = set()
    for lst in ("first_stage.load", "vendor_dlkm.load", "system_dlkm.load"):
        wanted |= {canon(line) for line in open(os.path.join(stock, lst)) if line.strip()}
    own = set()
    for dp, _dn, fns in os.walk(gki):
        own |= {canon(f) for f in fns if f.endswith(".ko")}
    opts = sorted({m["config"] for m in mods.values()
                   if m["config"] and canon(m["out"]) in wanted and canon(m["out"]) not in own})
    print("\n".join(opts))
    return 0


def forced(soc, opts_file):
    _kb, mods = registry(soc)
    opts = {line.split("=")[0].strip() for line in open(opts_file) if line.strip()}
    print("\n".join(sorted({m["name"] + "\t" + canon(m["out"]) for m in mods.values() if m["config"] in opts})))
    return 0


def owners(soc, log):
    _kb, mods = registry(soc)
    by_src, by_out = {}, {}
    for m in mods.values():
        by_out[canon(m["out"])] = m["name"]
        srcs = list(m["srcs"])
        for v in m["conditional_srcs"].values():
            for lst in (v.values() if isinstance(v, dict) else [v]):
                srcs += list(lst) if isinstance(lst, (list, tuple)) else []
        for s in srcs:
            by_src.setdefault(s, set()).add(m["name"])
    found = set()
    soc = soc.rstrip("/") + "/"
    for line in open(log, errors="replace"):
        e = re.match(r"(\S+?\.[ch]):\d+:\d+: (?:fatal )?error: ", line)
        if e:
            f = e.group(1).removeprefix(soc)
            # 头文件报错：归属所有列出它的模块，否则归属正在编译它的模块
            found |= by_src.get(f, set())
            continue
        e = re.search(r"^ERROR: modpost: .* \[(\S+\.ko)\] ", line) or re.search(r"\[(\S+\.ko)\] undefined", line)
        if e and canon(e.group(1)) in by_out:
            found.add(by_out[canon(e.group(1))])
    # 若编译错误报在未列入任何模块的文件上（例如被其它 .c #include 的 .c）：
    # 根据 make 输出的 "*** [...] Error" 定位目标 .o 所属模块
    for line in open(log, errors="replace"):
        e = re.search(r"\*\*\* \[\S+: (\S+)\.o\] Error", line)
        if e:
            f = e.group(1).removeprefix(soc) + ".c"
            found |= by_src.get(f, set())
    print("\n".join(sorted(found)))
    return 0


def main(argv):
    if argv[1] == "select":
        return select(*argv[2:8])
    if argv[1] == "wantopts":
        return wantopts(*argv[2:5])
    if argv[1] == "forced":
        return forced(argv[2], argv[3])
    if argv[1] == "owners":
        return owners(argv[2], argv[3])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
