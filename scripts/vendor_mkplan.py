#!/usr/bin/env python3
"""vendor_mkplan.py: 查找一加仅通过普通 Makefile 构建（无 Bazel 定义）的原厂模块，
按各 Makefile 中对应的 obj- 行定位。

用法：vendor_mkplan.py <tree> <wanted lists> <have dirs> <plan out> <search dir>...
  tree：源码构建副本（search dir 均相对于该目录）
  wanted lists、have dirs：含义同 vendor_kbuild.py（冒号分隔）
  plan out：每个目录一行：directory|options|module names —— Makefile 中用于开启目标模块的
        配置项（"obj-$(CONFIG_X) += name.o"），构建时统一置为 m

需在 vendor_kbuild.py 之后运行：已写入本脚本风格 Kbuild 的目录属于 Bazel package，会在此跳过。
"""
import os
import re
import sys

TREE, WANT, HAVE, PLAN = sys.argv[1:5]
SEARCH = sys.argv[5:]


def norm(n):
	n = os.path.basename(n.strip())
	return (n[:-3] if n.endswith(".ko") else n).replace("-", "_")


wanted = set()
for f in WANT.split(":"):
	if os.path.isfile(f):
		wanted |= {norm(l.split()[0]) for l in open(f) if l.strip() and not l.startswith("#")}
have = set()
for d in HAVE.split(":"):
	if os.path.isdir(d):
		have |= {norm(x) for x in os.listdir(d) if x.endswith(".ko")}

found = {}		# 模块名 -> (目录, 配置项)
for s in SEARCH:
	for dp, ds, fs in os.walk(os.path.join(TREE, s)):
		ds[:] = sorted(x for x in ds if not x.startswith("."))
		for f in ("Makefile", "Kbuild"):
			if f not in fs:
				continue
			text = open(os.path.join(dp, f), errors="ignore").read()
			if text.startswith("# OPMOD"):
				continue		# 已由 vendor_kbuild.py 接管的 Bazel package
			text = text.replace("\\\n", " ")
			for m in re.finditer(r"^\s*obj-(\$\((CONFIG_\w+)\)|m|y)\s*\+?=\s*(.+)$", text, re.M):
				for o in m.group(3).split():
					if o.endswith(".o"):
						n = norm(o[:-2])
						if n in wanted and n not in have and n not in found:
							found[n] = (os.path.relpath(dp, TREE), m.group(2) or "")

bydir = {}
for n, (d, opt) in sorted(found.items()):
	e = bydir.setdefault(d, [set(), []])
	if opt:
		e[0].add(opt)
	e[1].append(n)
	# 同时收集模块内部子组件的开关（"<name>-$(CONFIG_X) += part.o"）：例如 oplus_haptic 的
	# Awinic 与 SI 驱动（CONFIG_AW_HAPTIC、CONFIG_SIH_HAPTIC），若漏选则核心部分无法链接
	for f in ("Makefile", "Kbuild"):
		mf = os.path.join(TREE, d, f)
		if os.path.isfile(mf):
			mt = open(mf, errors="ignore").read().replace("\\\n", " ")
			for pm in re.finditer(r"^\s*([\w-]+)-\$\((CONFIG_\w+)\)\s*[:+]?=(.*)$", mt, re.M):
				if norm(pm.group(1)) != n:
					continue
				# 排除一加未公开源码的子组件（如 schedinfo 的 perf_schedinfo.c：
				# "No rule to make target 'perf_schedinfo.o'" 会拖垮整个模块）
				parts = [o[:-2] for o in pm.group(3).split() if o.endswith(".o")]
				if all(any(os.path.exists(os.path.join(TREE, d, o + x)) for x in (".c", ".S", ""))
						or re.search(r"^\s*%s-(?:y|objs)\s*[:+]?=" % re.escape(os.path.basename(o)), mt, re.M)
						for o in parts):
					e[0].add(pm.group(2))
with open(PLAN, "w") as p:
	for d, (opts, names) in sorted(bydir.items()):
		p.write("%s|%s|%s\n" % (d, " ".join(sorted(opts)), " ".join(names)))
print("vendor_mkplan: %d modules from %d Makefile directories" % (len(found), len(bydir)))
