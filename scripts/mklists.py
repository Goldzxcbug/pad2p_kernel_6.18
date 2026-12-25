#!/usr/bin/env python3
"""mklists.py <rd lib/modules dir> <stock dir> <report dir> [new list]: 生成本层（overlay）的模块加载清单。

  modules.load (+ .recovery, .charger)  first-stage init 清单：按原厂第一阶段顺序，仅保留本层已有模块，
                                        并将 k618_load 排在最后
  k618_batch.load                       由 k618_load 逐个派生子进程加载的模块：本层已有的原厂第二阶段
                                        （先 vendor_dlkm，后 system_dlkm）模块，按依赖顺序排列——因为
                                        switch_root 后本层 ramdisk 即被丢弃，而 ROM 自带的第二阶段仅有 6.6 模块
  modules.softdep                       depmod 生成内容，外加让 k618_load 排在所有第一阶段模块之后：
                                        本机第一阶段为并行加载（androidboot.load_modules_parallel），
                                        仅依赖关系与 pre-softdep 能保证先后顺序
  modules.options                       k618_load 及相关模块的参数
  modules.blocklist                     沿用原厂黑名单

若清单中列出缺失模块会导致 first-stage init 中止，因此所有清单只包含本层实际存在的模块。
EARLY 模块无论原厂归属哪份清单，都置于第一阶段最前：本机跨重启保留的 RAM console（pstore）由
qcom_dynamic_ramoops 建立，原厂 ROM 仅在第二阶段加载它——若 bring-up 阶段在第一阶段崩溃，将无日志可读。
pstore console 在注册时会回放缓冲区日志。
"""

import os
import shutil
import sys


EARLY = ["qcom_dynamic_ramoops"]
# LATE 模块无论原厂位于哪份清单，均移至批处理末尾：本移植新增驱动（scripts/build_extra.sh）
# 非开机必需，即使加载时卡死或 oops 也不会阻塞其它模块。其 probe 也会异步执行（cmdline 中
# 的 driver_async_probe=）。
LATE = ["oplus_bsp_synaptics_tcm2"]
# ……但下列模块不可加 async_probe=1：该选项会使模块内所有驱动后台异步 probe，而 cnss2 会在自身
# （已异步的）platform probe 中注册 PCI 驱动，未探测到芯片时又在原地注销；driver_detach() 随后会
# 永久等待所有后台 probe（包括它自身）完成（test-55：第一阶段卡死，kworker 停在 cnss_pci_init ->
# pci_unregister_driver -> async_synchronize_full）。原厂亦未加此选项加载。
SYNC = {"cnss2"}
# AFTER：强制某模块在另一模块之后加载，无论原厂清单如何排列。主线内核 zram 与一加 HybridSwap zram
# （独立 zram 驱动）争抢同一 CPU hotplug 状态与 zram-control 类：先加载者生效，后者 init 退出。
# 原厂先加载 HybridSwap（vendor_dlkm 早于 system_dlkm）；但在本批处理中它属于新驱动而被后置，
# 若不调整顺序则内核 zram 会抢占并导致 ColorOS 失去 HybridSwap。后置后，内核 zram 仅在 HybridSwap
# 未加载时作为兜底生效。
AFTER = {"zram": "oplus_bsp_hybridswap_zram"}
# new list（可选，每行一个模块名）：由 scripts/build_vendor.sh 从一加 6.6 源码移植过来的所有驱动。
# 它们同样归入 LATE，即使原厂在第一阶段加载也会移至批处理末尾，并在 modules.options 中加上
# async_probe=1：probe 后台执行，加载过程不阻塞等待（test-31：加载等待期间 probe 触发 oops 会卡死开机）。


def canon(name):
    return os.path.basename(name.strip()).removesuffix(".ko").replace("-", "_")


def read_list(path):
    return [line.strip() for line in open(path) if line.strip() and not line.startswith("#")]


def main(argv):
    rd, stock, report = argv[1], argv[2], argv[3]
    new = set()
    if len(argv) > 4 and os.path.isfile(argv[4]):
        new = {canon(line) for line in open(argv[4]) if line.strip()}
    # device/op13/bringup-hold.txt：在 boot-full.img 中暂扣不加载的新驱动
    bh = os.path.join(os.path.dirname(stock.rstrip("/")), "bringup-hold.txt")
    bringup = {canon(l) for l in open(bh) if l.strip() and not l.startswith("#")} if os.path.isfile(bh) else set()
    held_full = new & bringup
    late_names = set(LATE) | new
    have = {}
    for f in sorted(os.listdir(rd)):
        if not f.endswith(".ko"):
            continue
        key = canon(f)
        if key in have:
            sys.exit(f"mklists: ambiguous module name {key}: {have[key]} and {f}")
        have[key] = f
    blocked = {canon(line.split()[1]) for line in read_list(f"{stock}/modules.blocklist")
               if line.startswith("blocklist ")}
    deps = {}
    for line in open(f"{rd}/modules.dep"):
        m, _, d = line.strip().partition(":")
        deps[os.path.basename(m)] = [os.path.basename(x) for x in d.split()]

    first, missing_first = [], []
    for n in read_list(f"{stock}/first_stage.load"):
        k = canon(n)
        (first if k in have else missing_first).append(have.get(k, n))
    moved = [m for m in first if canon(m) in new]
    first = [m for m in first if canon(m) != "k618_load" and canon(m) not in new]
    early = [have[k] for k in EARLY if k in have]
    first = early + [m for m in first if m not in early]

    # init 在第一阶段实际加载的所有模块（含依赖）
    in_init, todo = set(), list(first)
    while todo:
        m = todo.pop()
        if m not in in_init:
            in_init.add(m)
            todo += deps.get(m, [])

    # 原厂第一阶段中的新驱动：移入批处理（除非被其它第一阶段模块依赖）
    # 无公开源码的原厂模块，按决策跳过（device/op13/no-source.txt）
    nosrc_file = os.path.join(os.path.dirname(stock.rstrip("/")), "no-source.txt")
    nosrc = {canon(l) for l in open(nosrc_file) if l.strip() and not l.startswith("#")} \
        if os.path.isfile(nosrc_file) else set()
    wanted, missing_second = [m for m in moved if m not in in_init
                              and canon(m) not in held_full], []
    for lst in ("vendor_dlkm.load", "system_dlkm.load"):
        for n in read_list(f"{stock}/{lst}"):
            k = canon(n)
            if k not in have:
                if k not in nosrc:
                    missing_second.append(os.path.basename(n))
            elif k in held_full:
                continue
            elif k not in blocked and have[k] not in in_init and have[k] not in wanted:
                wanted.append(have[k])
    # 原厂清单未列出的模块保留在本层供 modprobe 按需加载，绝不盲目自动加载：
    # 其中部分为自测模块（torture、KUnit），不应在手机上运行
    extra = sorted(f for k, f in have.items() if f not in in_init and f not in wanted
                   and k not in blocked and k != "k618_load"
                   and k not in held_full)
    ordered, placed = [], set()

    def place(m, path=()):
        if m in placed or m in in_init or m in path:
            return
        for d in deps.get(m, []):
            place(d, path + (m,))
        placed.add(m)
        ordered.append(m)
    late = [m for m in wanted if canon(m) in late_names]
    for m in wanted:
        if m not in late:
            place(m)
    for m in late:
        place(m)
    for name, before in AFTER.items():
        pos = {canon(m): i for i, m in enumerate(ordered)}
        if name in pos and before in pos and pos[name] < pos[before]:
            m = ordered.pop(pos[name])
            # 中间不能有依赖它的模块（否则会导致在其依赖之前加载）
            if any(m in deps.get(x, []) for x in ordered[pos[name]:pos[before]]):
                ordered.insert(pos[name], m)
            else:
                ordered.insert(pos[before], m)	# 紧随其后（因已 pop，索引已前移一位）

    init_list = first + ["k618_load.ko"]
    for name in ("modules.load", "modules.load.recovery", "modules.load.charger"):
        open(f"{rd}/{name}", "w").write("".join(m + "\n" for m in init_list))
    open(f"{rd}/k618_batch.load", "w").write("".join(m + "\n" for m in ordered))
    with open(f"{rd}/modules.softdep", "a") as f:
        f.write("# op13: the batch loader after the whole first stage\n")
        f.write("softdep k618_load pre: " + " ".join(canon(m) for m in first) + "\n")
    open(f"{rd}/modules.options", "w").write(
        "options k618_load list=/lib/modules/k618_batch.load dir=/lib/modules helper=/k618_umh\n"
        + "".join(f"options {canon(m)} async_probe=1\n" for m in late if canon(m) in new and canon(m) not in SYNC))
    shutil.copy(f"{stock}/modules.blocklist", f"{rd}/modules.blocklist")

    os.makedirs(report, exist_ok=True)
    open(f"{report}/first-stage-missing.txt", "w").write("".join(m + "\n" for m in missing_first))
    open(f"{report}/second-stage-missing.txt", "w").write("".join(m + "\n" for m in missing_second))
    print(f"mklists: first stage {len(first)} of the phone's {len(first) + len(missing_first)} "
          f"(+ k618_load); batch {len(ordered)}; {len(extra)} on demand only; "
          f"second-stage modules we lack: {len(missing_second)}; new drivers at the end: "
          f"{len([m for m in late if canon(m) in new])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
