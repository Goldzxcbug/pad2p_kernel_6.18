#!/usr/bin/env python3
"""tp_fix.py <ref kernel-6.18 dir> <techpack root>：复用参考仓的 techpack 修复项
（k618_tp_fix.py），过滤掉小米或 kalama 专属改动后以相同方式应用。

参考仓清单混合了 6.12 -> 6.18 构建修复与小米 13 系列设备适配（显示扩展、13 Ultra 相机、
kalama IPA 布局、5.15 video/EVA 副本）及其 ROM 5.15 时代用户空间兼容（smcinvoke 32 位 ABI、
synx v1、显示结构体）。OnePlus 13（sun）只需构建修复：其 6.6 时代用户空间与 6.12 版本的
smcinvoke ABI 完全一致（一加 SM8750 与 SM8850 源码中的 include/uapi/linux/smcinvoke.h 逐字相同）。
因此跳过文本中涉及小米机型、mi_disp、kalama、5.15 副本或 5.15 字样的修改项，并跳过 smcinvoke ABI
头文件及生成的小米显示文件。具备幂等性。"""

import os
import re
import sys

DEVICE = re.compile(r"xiaomi|\bmi_|k618_mi|mi_disp|ultra|nuwa|ishtar|fuxi|kalama|madrid|panel_id"
                    r"|-515|_515|k618_ois|k618_park|5\.15|5_15"
                    # 参考仓的 NFC probe 跟踪（本仓不生成其头文件）以及从 nxp i2c_drv.c 移除一加 boot_mode.h
                    # 的操作（OnePlus 13 副本需要其中的 get_boot_mode() 供工厂模式使用）
                    r"|K618_NFC_STEP|own boot driver", re.I)
# 参考仓将 smcinvoke ABI 缩窄回 5.15 版本（两份头文件副本）
SKIP_FILES = ("securemsm-kernel/include/uapi/linux/smcinvoke.h", "securemsm-kernel/include/linux/smcinvoke.h",
              # 为适配小米 5.15 DT 重定向的相机 interconnect 查询：其包装函数按 5.15 专属跳过，
              # 但重命名未跳过导致相机丢失 cam_soc_bus_client_register（test-48）。
              # OnePlus 13 的 DT（6.6 时代）本身已具备 6.5+ 所需的路径名。
              "camera-kernel/drivers/cam_utils/cam_soc_icc.c")
SKIP_GENERATED = ("display-drivers/msm/mi_disp_k618.c", "display-drivers/msm/mi_disp_k618.h")
# 仅在部分源码树结构体中存在字段的修改项：仅当指定头文件声明该字段时才应用。
# 参考仓 6.12 相机总线描述有 ubwc_clients_mask，而 OnePlus 13 的 6.6 相机树没有：盲目应用会导致
# 编译失败并回退到 OnePlus 15 相机驱动，其接口与 OnePlus 13 CamX 不兼容（test-57：相机黑屏、provider 卡死）
NEEDS_FIELD = {"ubwc_clients_mask":
               "camera-kernel/drivers/cam_isp/isp_hw_mgr/isp_hw/vfe_hw/vfe_bus/cam_vfe_bus_ver3.h"}
SKIP_REPOS = ("video-driver-515", "eva-kernel-515")


def load(ref):
    path = os.path.join(ref, "k618_tp_fix.py")
    ns = {"__file__": path, "__name__": "k618_tp_fix"}
    exec(compile(open(path, encoding="utf-8").read(), path, "exec"), ns)  # noqa: S102
    return ns


def main(argv):
    ns = load(argv[1])
    root = argv[2].rstrip("/")
    wrote = swept = applied = skipped = missing = 0
    for rel, text in ns["GENERATED"]:
        if rel in SKIP_GENERATED or rel.split("/")[0] in SKIP_REPOS:
            continue
        path = os.path.join(root, rel)
        if not os.path.isdir(os.path.dirname(path)):
            continue
        if not (os.path.exists(path) and open(path, encoding="utf-8").read() == text):
            open(path, "w", encoding="utf-8", newline="\n").write(text)
            wrote += 1
    for repo, old, new in ns["SWEEPS"]:
        if repo in SKIP_REPOS:
            continue
        for dp, _dn, fns in os.walk(os.path.join(root, repo)):
            for fn in fns:
                if not fn.endswith((".c", ".h")):
                    continue
                p = os.path.join(dp, fn)
                text = open(p, encoding="utf-8", errors="surrogateescape").read()
                if old in text:
                    open(p, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text.replace(old, new))
                    swept += 1
    # 剔除设备专属修改项，同时连带剔除所有引用了仅由设备修改项定义的 k618_ 符号的修改项
    # （例如小米 Wi-Fi 文件名：regdb 修改项引用了被跳过的小米块中定义的 k618_regdb_name，
    # 单独应用会导致 cnss2 无法编译）
    def device(rel, old, new):
        return rel.split("/")[0] in SKIP_REPOS or rel in SKIP_FILES or DEVICE.search(rel + old + new)
    DEF = re.compile(r"^[ \t]*(?:(?:static|const|unsigned|signed|struct\s+\w+|enum\s+\w+|\w+_t|char|int|long|"
                     r"bool|void|u8|u16|u32|u64)\s+\**)+(k618_\w+)\s*[=;(\[]", re.M)
    use = lambda s: set(re.findall(r"\bk618_\w+", s))
    dev = {i for i, e in enumerate(ns["EDITS"]) if device(*e)}
    while True:
        names = set()
        for i in dev:
            _rel, old, new = ns["EDITS"][i]
            names |= set(DEF.findall(new)) - set(DEF.findall(old))
        for i, (_rel, old, new) in enumerate(ns["EDITS"]):
            if i not in dev:
                names -= set(DEF.findall(new))
        more = {i for i, (_rel, old, new) in enumerate(ns["EDITS"])
                if i not in dev and (use(new) - use(old)) & names}
        if not more:
            break
        dev |= more
    for i, (rel, old, new) in enumerate(ns["EDITS"]):
        if i in dev:
            skipped += 1
            continue
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            continue
        need = [(f, h) for f, h in NEEDS_FIELD.items() if f in new and f not in old]
        if any(not os.path.exists(os.path.join(root, h)) or
               f not in open(os.path.join(root, h), encoding="utf-8", errors="surrogateescape").read()
               for f, h in need):
            skipped += 1
            continue
        text = open(path, encoding="utf-8", errors="surrogateescape").read()
        # 沿用参考仓的幂等判定规则（k618_tp_fix.py main()）
        if old in new:
            if new in text:
                continue
        elif new and new in text and old not in text:
            continue
        if old not in text:
            missing += 1
            print(f"tp_fix: {rel}: text to change not found", file=sys.stderr)
            continue
        open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text.replace(old, new))
        applied += 1
    # smcinvoke：每条不带附带数据的回复都会打一行错误日志，单次开机 500+ 行，实际并非异常
    # （JlANBA/op13_kernel_6.18 9dcbdbb）
    smc = os.path.join(root, "securemsm-kernel/smcinvoke/compat/smcinvoke.c")
    if os.path.exists(smc):
        text = open(smc, encoding="utf-8", errors="surrogateescape", newline="").read()
        old, new = ('pr_%s("%%s: invalid scenario\\n", __func__);' % x for x in ("err", "debug"))
        if old in text:
            open(smc, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text.replace(old, new))
            applied += 1
        elif new not in text:
            missing += 1
            print("tp_fix: smcinvoke.c: text to change not found", file=sys.stderr)
    print(f"tp_fix: {wrote} generated, {swept} sweep hits, {applied} edits applied, "
          f"{skipped} device-specific skipped, {missing} not found")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
