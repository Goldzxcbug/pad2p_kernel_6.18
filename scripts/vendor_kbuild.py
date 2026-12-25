#!/usr/bin/env python3
"""vendor_kbuild.py: 根据 bzl_eval.py 的输出生成一加模块的 Kbuild 文件与构建顺序计划。

用法：vendor_kbuild.py <modules.json> <tree> <wanted lists> <have dirs> <plan out>
  tree：源码根的构建副本（含 vendor/oplus/...）；每个模块在对应目录下生成 <package>/Kbuild.<name>，
        package 根目录的 Kbuild 按 make 传入的 OPMOD=<name> 包含对应文件，从而同一 package 下的
        多模块共享源码，但各自以独立编译标志编入独立输出目录（make MO=）
  wanted lists：原厂模块清单（冒号分隔）；凡原厂加载的模块，或被待构建模块依赖的模块，均纳入构建
  have dirs：已构建模块所在目录（冒号分隔）；其中已有模块不再重复构建，其 Module.symvers 供下游引用
  plan out：按依赖顺序输出，每行一个模块：name|package|out base|needed names

参照 Kleaf 的 ddk_module 语义：模块的 include 目录（includes、linux_includes）及其所用头文件 target
的目录同时作用于自身和所有依赖它的模块；local_defines 与 copts 仅作用于自身；其 defconfig 选项通过
宏定义注入（CONFIG_X=1、CONFIG_X_MODULE=1 或具体值）。
"""
import json
import os
import re
import sys

MODS, TREE, WANT, HAVE, PLAN = sys.argv[1:6]
d = json.load(open(MODS))
mods = d["modules"]
headers = d["headers"]


def norm(n):
	n = os.path.basename(n)
	if n.endswith(".ko"):
		n = n[:-3]
	return n.replace("-", "_")


wanted = set()
for f in WANT.split(":"):
	if os.path.isfile(f):
		for line in open(f):
			line = line.split("#")[0].strip()
			if line:
				wanted.add(norm(line.split()[0]))
have = set()
for dd in HAVE.split(":"):
	if os.path.isdir(dd):
		have |= {norm(x) for x in os.listdir(dd) if x.endswith(".ko")}

# 原厂以同目录 Makefile 另行命名的 Bazel 孪生模块：统一按原厂名称构建或判定为已构建，
# 避免两个模块导出重复符号
ALIAS = {"oplus_bsp_dft_olc": "olc", "oplus_bsp_dft_kernel_fb": "kernel_fb"}
for m in mods:
	if norm(m["out"]) in ALIAS:
		m["out"] = ALIAS[norm(m["out"])] + ".ko"

# 已被内核自身功能替代的一加模块：移出构建计划，并从引用它们的模块依赖中剔除。
# oplus_bsp_zsmalloc 实为 6.6 的 mm/zsmalloc.c 重命名副本；HybridSwap 的 zram 改为直接使用内核自带
# zsmalloc（见 scripts/oplus_fix.py）
REPLACED = {"oplus_bsp_zsmalloc"} | {norm(x) for x in os.environ.get("SKIP_MODS", "").split() if x.strip()}
gone = {"%s:%s" % (m["package"], m["name"]) for m in mods if norm(m["out"]) in REPLACED}
mods = [m for m in mods if norm(m["out"]) not in REPLACED]
for m in mods:
	m["deps"] = [x for x in m["deps"] if x not in gone]
wanted -= REPLACED

by_label = {"%s:%s" % (m["package"], m["name"]): m for m in mods}
by_out = {}
for m in mods:
	by_out.setdefault(norm(m["out"]), m)


def exported_includes(m, seen=None):
	"""返回模块暴露给自身及其依赖方的头文件目录列表（TREE 中的绝对路径）。"""
	seen = seen if seen is not None else set()
	key = "%s:%s" % (m["package"], m["name"])
	if key in seen:
		return []
	seen.add(key)
	out = [os.path.normpath(os.path.join(TREE, m["package"], i))
		for i in m["includes"] + m["linux_includes"]]
	for dep in m["deps"] + m["hdrs"]:
		if dep in headers:
			out += header_includes(dep, seen)
		elif dep in by_label:
			out += exported_includes(by_label[dep], seen)
	return out


def header_includes(label, seen):
	"""返回头文件 target 自身及其汇总的下游头文件 target 的目录列表。"""
	if label in seen or label not in headers:
		return []
	seen.add(label)
	h = headers[label]
	out = [os.path.join(TREE, i) for i in h["includes"] + h["linux_includes"]]
	for t in h.get("targets", []):
		out += header_includes(t, seen)
	return out


# 待构建集合：目标清单中尚未构建的模块及其传递依赖
todo, order, state = {}, [], {}


planned = set()		# 已入计划的输出模块名：无论多少 package 定义同名模块，仅构建一份


def need(m):
	key = "%s:%s" % (m["package"], m["name"])
	if state.get(key) == 2:
		return
	if norm(m["out"]) in planned:
		# 另一 package 的同名模块已在计划中（例如 oplus_audio_netlink 同时在一加音频包与高通
		# audio-kernel 中定义）：若两者都编，modpost 会报所有导出符号重复
		state[key] = 2
		return
	if state.get(key) == 1:
		print("vendor_kbuild: dependency loop at %s" % key)
		return
	state[key] = 1
	for dep in m["deps"]:
		if dep in by_label and norm(by_label[dep]["out"]) not in have:
			need(by_label[dep])
	state[key] = 2
	planned.add(norm(m["out"]))
	order.append(m)


for name in sorted(wanted):
	if name in by_out and name not in have:
		need(by_out[name])

plan = open(PLAN, "w")
for m in order:
	base = norm(m["out"])
	pkgdir = os.path.join(TREE, m["package"])
	objs = []
	for s in m["srcs"]:
		if s.endswith(".c") or s.endswith(".S"):
			objs.append(s[:-2] + ".o")
	flags = ["-I$(src)"] + ["-I" + i for i in exported_includes(m)]
	for dfn in m["local_defines"]:
		# 高通布局下以宏定义传入的 trace 头文件目录原本相对于内核 include/trace
		# （如 GSI_TRACE_INCLUDE_PATH=../../../../vendor/qcom/...）：改写为 TREE 下的绝对路径
		tm = re.match(r"(\w*TRACE_INCLUDE_PATH)=(.*)$", dfn)
		if tm and "vendor/" in tm.group(2):
			dfn = "%s=%s" % (tm.group(1), os.path.join(TREE, tm.group(2)[tm.group(2).index("vendor/"):]))
		flags.append("-D" + dfn)
	# ddk_module 会继承所依赖模块的配置项，与 Kleaf 向下传递行为一致
	# （例如 Wi-Fi 通过依赖 ipam 获取 dataipa 的 CONFIG_IPA3；缺少它时 qcacld 会误用 IPA 桩实现）
	opts, seen, todo = {}, set(), [x for x in m["deps"] if x in by_label]
	while todo:
		d = todo.pop()
		if d in seen:
			continue
		seen.add(d)
		for opt, val in by_label[d]["defconfig_options"]:
			opts.setdefault(opt, val)
		todo += [x for x in by_label[d]["deps"] if x in by_label]
	opts.update(dict(m["defconfig_options"]))
	for opt, val in opts.items():
		if val == "y":
			flags.append("-D%s=1" % opt)
		elif val == "m":
			flags.append("-D%s_MODULE=1" % opt)
		elif val not in ("n", ""):
			flags.append("-D%s=%s" % (opt, val if val.lstrip("-").isdigit() or val.startswith("0x")
				else '\\"%s\\"' % val))
	# Bazel 的 $(location ...) 对 make 无意义：移除该 copt 及其紧邻的前置 -include/-I 等参数
	# （如相机生成的 banner 头文件，缺失时源码会回退到默认值）
	copts = [c for c in m["copts"] if isinstance(c, str)]
	for i, c in enumerate(copts):
		if "$(location" in c:
			copts[i] = None
			if i and copts[i - 1] in ("-include", "-I", "-isystem", "-iquote"):
				copts[i - 1] = None
	flags += [c for c in copts if c is not None]
	with open(os.path.join(pkgdir, "Kbuild.%s" % base), "w") as k:
		k.write("# from %s:%s (OnePlus' Bazel definition)\n" % (m["package"], m["name"]))
		k.write("obj-m += %s.o\n" % base)
		if objs != [base + ".o"]:
			k.write("%s-y := %s\n" % (base, " ".join(objs)))
		k.write("ccflags-y += %s\n" % " ".join(f.replace("$(src)", "$(src)") for f in flags))
	with open(os.path.join(pkgdir, "Kbuild"), "w") as k:
		k.write("# OPMOD=<module> picks the module (scripts/vendor_kbuild.py)\ninclude $(src)/Kbuild.$(OPMOD)\n")
	needs = [norm(by_label[x]["out"]) for x in m["deps"] if x in by_label]
	plan.write("%s|%s|%s|%s\n" % (base, m["package"], base, " ".join(needs)))
plan.close()
print("vendor_kbuild: %d modules to build (%d wanted by stock lists have a Bazel definition; %d built already)"
	% (len(order), len([n for n in wanted if n in by_out]), len([n for n in wanted if n in by_out and n in have])))
