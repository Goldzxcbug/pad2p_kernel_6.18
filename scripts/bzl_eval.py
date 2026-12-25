#!/usr/bin/env python3
"""bzl_eval.py: 在不依赖 Bazel 的情况下解析一加 Bazel (Kleaf) 构建中的模块定义。

一加在 Starlark 中定义了 OnePlus 13 的所有树外驱动：BUILD.bazel 文件加载
oplus_local_modules.bzl（充电模块另有一组辅助脚本），其 define_oplus_ddk_module() 调用经由
一加自带宏文件最终到达 Kleaf 的 ddk_module()。Starlark 与 Python 足够接近，此处可直接以 Python
运行这些文件，仅用轻量替身替换 Bazel 内置项（load、glob、select、package 及规则函数）。
一加的宏文件原样执行；仅最底层的 ddk_module() 与 ddk_headers() 由本脚本接管，用于记录其入参。

用法：bzl_eval.py <tree root> <out.json> <package dir>...
  tree root：Bazel label 的根目录（包含 vendor/oplus/...）
  package dir：根目录下需递归查找 BUILD.bazel 的子目录

输出：{"modules": [...], "headers": {...}} —— 每个模块包含所属 package、输出名、源文件列表
（已展开 glob 和 conditional_srcs）、头文件目录、宏定义、copts、链接依赖模块、引用的头文件 target，
以及 kconfig/defconfig 文件；每个头文件 target 记录其导出目录。
"""
import fnmatch
import json
import os
import re
import sys
import types

ROOT = os.path.abspath(sys.argv[1])
OUT = sys.argv[2]
PKGS = sys.argv[3:]
# 求值目标配置：sun、perf、一加 6.6 内核
TARGET, VARIANT = "sun", "perf"
# 源码树面向的内核版本（一加脚本据此选择代码路径）：OnePlus 13 树为 6.6，OnePlus 15 树为 6.12（BZL_KVER）
KVER = os.environ.get("BZL_KVER", "6.6")
MACROS = os.environ.get("BZL_MACROS") or os.path.join(ROOT, "kernel_platform/oplus/bazel")
# conditional_srcs 与 select() 检测所用的内核配置：原厂 6.6 配置叠加各模块自身的 defconfig（记录模块时应用）
CONFIG = {}

modules, headers, errors = [], {}, []


def stock_config(path):
	for line in open(path, errors="ignore"):
		m = re.match(r"(CONFIG_\w+)=(.*)", line.strip())
		if m:
			CONFIG[m.group(1)] = m.group(2).strip('"')


class Glob:
	"""native.glob：相对于当前正在求值的 BUILD 文件所在 package（与 Bazel 一致，即使从其它文件的宏内调用也是如此）。"""

	def __call__(self, include, exclude=(), allow_empty=True, exclude_directories=1):
		base = os.path.join(ROOT, CUR["pkg"])
		files = LISTING.get(base)
		if files is None:		# 每个 package 只遍历一次：Wi-Fi 的构建文件会调用 glob() 数百次
			files = []
			for d, ds, fs in os.walk(base, followlinks=True):
				ds[:] = [x for x in ds if not x.startswith(".")]
				for f in fs:
					files.append(os.path.relpath(os.path.join(d, f), base))
			LISTING[base] = files
		if isinstance(include, str):
			include = [include]
		# 纯文件名（Wi-Fi 绝大多数情况）：直接查集合，不做正则匹配
		if not exclude and all(not any(c in p for c in "*?[") for p in include):
			have = LISTSET.get(base) or LISTSET.setdefault(base, set(files))
			return sorted(p for p in include if p in have)
		rxs, exs = [rx(p) for p in include], [rx(p) for p in exclude]
		return sorted(p for p in files if any(r.fullmatch(p) for r in rxs) and not any(r.fullmatch(p) for r in exs))


def noop(*a, **k):
	return None


class Native(types.SimpleNamespace):
	pass


class Anything:
	"""attr、ctx 等对象的占位类：访问任意属性均返回空操作函数。"""

	def __getattr__(self, n):
		return noop


def rule(implementation=None, **k):
	"""自定义规则（如充电模块的生成头文件）：此处只需完成定义，实际产物由构建脚本生成。"""
	return noop


def startype(x):
	"""Starlark 的 type()：返回类型名字符串，供充电模块脚本进行类型比较。"""
	for t, n in ((bool, "bool"), (int, "int"), (str, "string"), (dict, "dict"), (list, "list"),
			(tuple, "tuple"), (type(None), "NoneType")):
		if isinstance(x, t):
			return n
	return "function" if callable(x) else "struct"


class Depset(list):
	"""depset()：带 Starlark 风格 to_list() 方法的列表。"""

	def __init__(self, direct=None, transitive=None, **k):
		super().__init__(direct or [])
		for t in transitive or []:
			self.extend(t)

	def to_list(self):
		return list(self)


def struct(**k):
	return types.SimpleNamespace(**k)


def fail(msg="", *a):
	raise RuntimeError("fail(): %s" % msg)


def select(d, no_match_error=None):
	"""配置条件的 select()：优先匹配当前目标，否则回退到默认值。高通的 socrepo_true/false 用于区分
	6.12 风格 soc-repo 构建与 msm-kernel 构建：当前 6.6 源码按 msm-kernel 方式构建（false）。"""
	for k, v in d.items():
		if str(k).endswith("socrepo_false"):
			return v
	for k, v in d.items():
		if TARGET in str(k) and VARIANT in str(k):
			return v
	for k, v in d.items():
		if TARGET in str(k):
			return v
	return d.get("//conditions:default", [] if not d else type(list(d.values())[0])())


def label_to_path(pkg, label):
	"""将 Bazel label 转换为 (package 目录, target 名称)。"""
	if label.startswith("//"):
		p, _, n = label[2:].partition(":")
		return p, n or os.path.basename(p)
	if label.startswith(":"):
		return pkg, label[1:]
	if ":" in label:
		p, _, n = label.partition(":")
		return os.path.join(pkg, p), n
	return pkg, label


def ddk_module(name, srcs=(), out=None, local_defines=None, copts=None, includes=None,
		conditional_srcs=None, linux_includes=None, hdrs=None, deps=(), kernel_build="",
		kconfig=None, defconfig=None, config=None, **kw):
	if "_%s_" % TARGET not in kernel_build + "_" and not kernel_build.endswith("%s_%s" % (TARGET, VARIANT)):
		return		# 跳过一加为其它平台（如 parrot）构建的目标
	pkg = CUR["pkg"]
	conf = dict(CONFIG)
	defs = []
	for opt, val in PKG_CONF.get(pkg, {}).items():
		conf[opt] = val
		defs.append((opt, val))
	if defconfig:
		for f in resolve_files(pkg, defconfig):
			for line in open(os.path.join(ROOT, f), errors="ignore"):
				# 同时支持 "export CONFIG_X=y"（dataipa 的 .conf 文件由 genrule 经 sed 处理）
				m = re.match(r"(?:export\s+)?(CONFIG_\w+)=(.*)", line.strip())
				if m:
					conf[m.group(1)] = m.group(2).strip('"')
					defs.append((m.group(1), m.group(2).strip('"')))
	# 模块自身的 Kconfig：按 Kleaf 规则启用依赖满足且默认 y 的 bool 选项
	# （例如 datarmnet 的 RMNET_LA_PLATFORM：未开启时 rmnet_ctl.h 的内联桩会与 rmnet_ctl_client.c 冲突，见 run 45427714881）
	for f in (resolve_files(pkg, kconfig) if kconfig else []):
		for opt in kconfig_defaults(os.path.join(ROOT, f), conf):
			if opt not in conf:
				conf[opt] = "y"
				defs.append((opt, "y"))
	def record(name, out, srcs, conditional_srcs, deps, includes, linux_includes, local_defines,
			copts, hdrs):
		files = list(srcs or [])
		for opt, branches in (conditional_srcs or {}).items():
			on = conf.get(opt, "n") in ("y", "m")
			files += branches.get(on, [])
		ko = []
		for d in deps or ():
			if not isinstance(d, str) or d.startswith("//msm-kernel") or d.startswith("//soc-repo:all"):
				continue
			ko.append("%s:%s" % label_to_path(pkg, d))
		modules.append({
			"package": pkg, "name": name, "out": out or name + ".ko",
			"srcs": [s for s in files if isinstance(s, str)],
			"includes": list(includes or []), "linux_includes": list(linux_includes or []),
			"local_defines": list(local_defines or []), "copts": [resolve_location(pkg, c) for c in copts or []],
			"deps": ko,
			"hdrs": ["%s:%s" % label_to_path(pkg, h) for h in (hdrs or []) if isinstance(h, str) and
				(h.startswith(":") or h.startswith("//"))],
			"kconfig": resolve_files(pkg, kconfig) if kconfig else [],
			"defconfig": resolve_files(pkg, defconfig) if defconfig else [],
			"defconfig_options": defs,
		})

	# 高通 techpack（video、EVA、SPU 等）将多个模块声明为单个 ddk_module 的 ddk_submodule：
	# 每个子模块各自作为独立模块输出，并继承父模块配置
	subs = [SUBS[k] for k in ("%s:%s" % label_to_path(pkg, d) for d in deps or () if isinstance(d, str))
		if k in SUBS]
	for sm in subs:
		record(sm["name"], sm["out"], list(sm["srcs"]) + list(srcs or []),
			dict(sm["conditional_srcs"] or {}, **(conditional_srcs or {})),
			[d for d in list(sm["deps"]) + list(deps or ()) if not (isinstance(d, str) and
				"%s:%s" % label_to_path(pkg, d) in SUBS)],
			list(sm["includes"] or []) + list(includes or []), linux_includes,
			list(sm["local_defines"] or []) + list(local_defines or []),
			list(sm["copts"] or []) + list(copts or []), hdrs)
	if not subs:
		record(name, out, srcs, conditional_srcs, deps, includes, linux_includes, local_defines,
			copts, hdrs)


SUBS = {}


def ddk_submodule(name, srcs=(), out=None, deps=(), local_defines=(), copts=(), includes=(),
		conditional_srcs=None, **kw):
	SUBS["%s:%s" % (CUR["pkg"], name)] = {"name": name, "out": out or name + ".ko",
		"srcs": list(srcs or []), "deps": list(deps or []), "local_defines": list(local_defines or []),
		"copts": list(copts or []), "includes": list(includes or []),
		"conditional_srcs": conditional_srcs}


def kconfig_defaults(path, conf):
	"""返回 Kconfig 文件中无条件 "default y"（或 "def_bool y"）且所有 "depends on" 在 conf 中成立的
	bool 选项的 CONFIG_ 名称；包含符号、!、&&、|| 和括号以外语法的表达式按不成立处理。"""
	blocks, cur = [], None
	for line in open(path, errors="ignore"):
		t = line.strip()
		m = re.match(r"(?:menu)?config\s+(\w+)$", t)
		if m:
			cur = {"name": m.group(1), "type": None, "default": False, "deps": []}
			blocks.append(cur)
			continue
		if cur is None:
			continue
		if re.match(r"(bool|tristate|string|int|hex)\b", t):
			cur["type"] = t.split()[0]
		elif re.match(r"def_bool\s+y\s*$", t):
			cur["type"], cur["default"] = "bool", True
		elif re.match(r"default\s+y\s*$", t):
			cur["default"] = True
		elif t.startswith("depends on "):
			cur["deps"].append(t[len("depends on "):])
		elif re.match(r"(endmenu|endif|if |menu |choice|endchoice|source )", t):
			cur = None

	def holds(expr):
		if not re.fullmatch(r"[\w\s!&|()]*", expr):
			return False
		py = re.sub(r"\b([A-Za-z_]\w*)\b",
			lambda m: str(conf.get("CONFIG_" + m.group(1), "n") in ("y", "m")), expr)
		py = py.replace("&&", " and ").replace("||", " or ").replace("!", " not ")
		try:
			return bool(eval(py, {"__builtins__": {}}, {}))
		except Exception:
			return False
	return ["CONFIG_" + b["name"] for b in blocks
		if b["type"] == "bool" and b["default"] and all(holds(d) for d in b["deps"])]


def resolve_location(pkg, c):
	"""将已知生成文件的 copt "$(location <label>)" 解析为源码树内路径
	（未能解析的会在 vendor_kbuild.py 中连同前置 -include 一并丢弃）。"""
	if not isinstance(c, str):
		return c
	m = re.fullmatch(r"\$\(location\s+([^)\s]+)\)", c.strip())
	if m:
		p, n = label_to_path(pkg, m.group(1))
		f = GENRULES.get(os.path.normpath(os.path.join(p, n)))
		if f and len(f) == 1:
			return os.path.join(ROOT, f[0])
	return c


def resolve_files(pkg, x):
	"""将单个或多个 label 解析为 package 相对路径：普通文件或由拼接型 genrule
	（如 Wi-Fi 的 defconfig：cat $(SRCS) > $@）产出的源列表。"""
	out = []
	for one in (x if isinstance(x, (list, tuple)) else [x]):
		if not isinstance(one, str):
			continue
		p, n = label_to_path(pkg, one)
		f = os.path.normpath(os.path.join(p, n))
		if os.path.isfile(os.path.join(ROOT, f)):
			out.append(f)
		elif f in GENRULES:
			out += GENRULES[f]
	return out


GENRULES = {}


def write_file(name=None, out=None, content=(), **kw):
	"""skylib 的 write_file：camera-kernel 用它生成整个 defconfig（project_defconfig.bzl），
	此前为空操作导致相机模块缺失所有配置项。产物写入 <tree>/.bzl_gen 下。"""
	if not name or not out:
		return
	pkg = CUR["pkg"]
	rel = os.path.normpath(os.path.join(".bzl_gen", pkg, out))
	os.makedirs(os.path.dirname(os.path.join(ROOT, rel)), exist_ok=True)
	with open(os.path.join(ROOT, rel), "w") as f:
		f.write("\n".join(str(c) for c in (content or [])))
	for o in (name, out):
		GENRULES[os.path.normpath(os.path.join(pkg, o))] = [rel]


# 模块构建所针对的内核源码树：即 Bazel 中的 //common
KSRC = os.environ.get("BZL_KSRC") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "common")


def grep_genrule(name, outs, cmd):
	"""Wi-Fi 特性探测 genrule：通过 grep 内核源码（grep -qF "<pattern>" $(location //common:<file>)），
	命中时向供模块 -include 的头文件写入 "#define <flag> (1)"。此处直接针对 6.18 内核运行，
	使 Wi-Fi 自动走 6.18 的 cfg80211 代码路径（如 CFG80211_MLO_KEY_OPERATION_SUPPORT：带 link_id 的
	key ops）。返回是否匹配为此类 genrule。"""
	probes = re.findall(r'grep\s+-qF\s+"([^"]*)"\s+\$\(location\s+//common:([^)\s]+)\)\s*;\s*then\s*'
		r'echo\s+"([^"]*)"\s*>>\s*"?\$@"?', cmd or "")
	if not probes:
		return False
	pkg = CUR["pkg"]
	lines = []
	for pattern, f, line in probes:
		try:
			if pattern in open(os.path.join(KSRC, f), errors="ignore").read():
				lines.append(line)
		except OSError:
			pass
	for o in list(outs or [])[:1]:
		rel = os.path.normpath(os.path.join(".bzl_gen", pkg, o))
		os.makedirs(os.path.dirname(os.path.join(ROOT, rel)), exist_ok=True)
		with open(os.path.join(ROOT, rel), "w") as fh:
			fh.write("\n".join(lines) + "\n")
		for key in list(outs or []) + ([name] if name else []):
			GENRULES[os.path.normpath(os.path.join(pkg, key))] = [rel]
	return True


def printf_genrule(name, outs, cmd):
	"""仅打印字符串 #define 的 genrule（如相机 banner：源自 date/whoami/uname -n 的
	CAMERA_COMPILE_TIME/_BY/_HOST）：输出同名宏但使用固定值（保持可复现构建与编译缓存命中）。
	返回是否匹配为此类 genrule。"""
	defs = re.findall(r"printf\s+'#define\s+(\w+)\s+\"%s\"(?:\\n|\n)'", cmd or "")
	if not defs or len(defs) != (cmd or "").count("printf"):
		return False
	pkg = CUR["pkg"]
	for o in list(outs or [])[:1]:
		rel = os.path.normpath(os.path.join(".bzl_gen", pkg, o))
		os.makedirs(os.path.dirname(os.path.join(ROOT, rel)), exist_ok=True)
		with open(os.path.join(ROOT, rel), "w") as fh:
			fh.write("".join('#define %s "op13"\n' % d for d in defs))
		for key in list(outs or []) + ([name] if name else []):
			GENRULES[os.path.normpath(os.path.join(pkg, key))] = [rel]
	return True


def genrule(name=None, outs=(), srcs=(), cmd="", **kw):
	"""native.genrule：支持源文件拼接（dataipa 会经 sed -e 's/^export //g' 处理，本脚本读取
	defconfig 时已自行剥离），以及 Wi-Fi 的内核特性探测。"""
	if grep_genrule(name, outs, cmd) or printf_genrule(name, outs, cmd):
		return
	if not re.fullmatch(r"\s*cat\s+\$\(SRCS\)\s*(?:\|\s*sed\s+-e\s+'s/\^export //g?'\s*)?>\s*\$@\s*", cmd or ""):
		return
	pkg = CUR["pkg"]
	files = resolve_files(pkg, list(srcs or []))
	for o in list(outs or []) + ([name] if name else []):
		GENRULES[os.path.normpath(os.path.join(pkg, o))] = files


def ddk_headers(name, hdrs=(), includes=(), linux_includes=(), **kw):
	pkg = CUR["pkg"]
	# 仅封装单个生成文件的 header target 在 $(location ...) 中直接代表该文件（如 camera_banner）
	gen = [GENRULES.get(os.path.normpath(os.path.join(*label_to_path(pkg, h)))) for h in (hdrs or [])
		if isinstance(h, str) and h.startswith(":")]
	if len(gen) == 1 and gen[0] and len(gen[0]) == 1:
		GENRULES[os.path.normpath(os.path.join(pkg, name))] = gen[0]
	headers["%s:%s" % (pkg, name)] = {
		"package": pkg,
		"includes": [os.path.normpath(os.path.join(pkg, i)) for i in includes or ()],
		"linux_includes": [os.path.normpath(os.path.join(pkg, i)) for i in linux_includes or ()],
		"hdrs": [h for h in (hdrs or []) if isinstance(h, str)],
		# 该 target 汇总的其它头文件 target（如高通 audio_headers 仅为其它 target 的集合）
		# （裸 target 名同样视为 label：如 video 的 "sun_headers"、"vidc_headers"）
		"targets": ["%s:%s" % label_to_path(pkg, h if h.startswith((":", "//")) else ":" + h)
			for h in (hdrs or []) if isinstance(h, str)
			and (h.startswith(":") or h.startswith("//") or re.fullmatch(r"[A-Za-z0-9_-]+", h))],
	}


CUR = {"pkg": ""}
LISTING, LISTSET, RX = {}, {}, {}


def rx(pat):
	"""将 glob 模式转为正则表达式；Bazel 的 ** 可匹配任意层级目录。"""
	if pat not in RX:
		RX[pat] = re.compile(re.escape(pat).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*")
			.replace(r"\*", "[^/]*").replace(r"\?", "[^/]"))
	return RX[pat]
PKG_CONF = {}
CACHE = {}


def shim_modules():
	paths = types.SimpleNamespace(join=os.path.join, basename=os.path.basename,
		dirname=os.path.dirname, relativize=os.path.relpath, normalize=os.path.normpath)
	sets = types.SimpleNamespace(make=set, to_list=list, union=lambda *s: set().union(*s),
		contains=lambda s, x: x in s)
	return {
		"//build/kernel/kleaf:kernel.bzl": {"ddk_module": ddk_module, "ddk_headers": ddk_headers,
			"ddk_submodule": ddk_submodule,
			"kernel_module": noop, "kernel_module_group": noop, "ddk_config": noop,
			"kernel_modules_install": noop},
		"//build/kernel/kleaf:hermetic_tools.bzl": {"hermetic_genrule": noop, "hermetic_exec": noop},
		"//build/kernel/oplus:oplus_modules_dist.bzl": {"ddk_copy_to_dist_dir": noop},
		"//msm-kernel:target_variants.bzl": {"get_all_la_variants": lambda: [(TARGET, VARIANT)],
			"get_all_variants": lambda: [(TARGET, VARIANT)],
			"la_variants": [VARIANT], "la_targets": [TARGET]},
		# 6.12 源码树以 SoC 仓库名命名该路径
		"//soc-repo:target_variants.bzl": {"get_all_la_variants": lambda: [(TARGET, VARIANT)],
			"get_all_variants": lambda: [(TARGET, VARIANT)],
			"la_variants": [VARIANT], "la_targets": [TARGET]},
		"//build/bazel_common_rules/dist:dist.bzl": {"copy_to_dist_dir": noop},
		"@bazel_skylib//lib:paths.bzl": {"paths": paths},
		"@bazel_skylib//lib:sets.bzl": {"sets": sets},
		"@bazel_skylib//rules:write_file.bzl": {"write_file": write_file},
		"@rules_pkg//pkg:install.bzl": {"pkg_install": noop},
		"@rules_pkg//pkg:mappings.bzl": {"pkg_files": noop, "strip_prefix": Anything(), "pkg_filegroup": noop},
		"@bazel_skylib//rules:common_settings.bzl": {"bool_flag": noop, "string_flag": noop,
			"int_flag": noop, "string_list_flag": noop, "BuildSettingInfo": noop},
	}


SHIMS = None


def builtins_for(pkg):
	nat = Native(glob=Glob(), genrule=genrule, filegroup=noop, alias=noop, exports_files=noop,
		sh_binary=noop, py_binary=noop, cc_library=noop, package_name=lambda: pkg,
		existing_rule=lambda n: None, existing_rules=lambda: {})
	return {
		"native": nat, "glob": nat.glob, "struct": struct, "fail": fail, "select": select,
		"package": noop, "genrule": genrule, "filegroup": noop, "alias": noop, "exports_files": noop,
		"py_binary": noop, "sh_binary": noop, "cc_library": noop, "config_setting": noop,
		"bool_flag": noop, "string_flag": noop, "licenses": noop,
		"True": True, "False": False, "None": None, "print": lambda *a, **k: None,
		"ddk_module": ddk_module, "ddk_headers": ddk_headers,
		"visibility": noop, "rule": rule, "attr": Anything(), "provider": lambda *a, **k: noop,
		"DefaultInfo": noop, "depset": Depset, "Label": lambda x: x, "type": startype,
	}


def load_file(path, pkg):
	"""执行单个 .bzl 文件（仅执行一次）并返回其全局符号表。"""
	key = os.path.normpath(path)
	if key in CACHE:
		return CACHE[key]
	env = builtins_for(pkg)
	env["load"] = lambda label, *names, **alias: do_load(env, pkg, label, names, alias)
	src = open(path, errors="ignore").read()
	CACHE[key] = env
	exec(compile(src, path, "exec"), env)
	# 充电模块按目标平台区分的配置（charger/bazel/defconfig/config_define.bzl）仅含 canoe（SM8850）
	# 而无 sun：两者采用相同的 ADSP 充电架构与 charger-v2 框架，故 sun 直接复用之
	cfg = env.get("oplus_config")
	if isinstance(cfg, dict) and "qcom" in cfg:
		if TARGET not in cfg["qcom"] and "canoe" in cfg["qcom"]:
			cfg["qcom"][TARGET] = cfg["qcom"]["canoe"]
		# 在高通 6.6 上，这些选项即为其模块的构建配置（conditional_srcs 与 #ifdef 均会检测）：
		# 暂存供当前求值的 package 使用
		PKG_CONF[CUR["pkg"]] = dict(cfg["qcom"].get(TARGET, {}).get(VARIANT, {}))
	return env


def do_load(env, pkg, label, names, alias):
	global SHIMS
	if SHIMS is None:
		SHIMS = shim_modules()
	if label in SHIMS:
		src = SHIMS[label]
	elif label.startswith("//build/kernel/oplus:"):
		src = load_file(os.path.join(MACROS, label.split(":", 1)[1]), "@macros")
	elif label.startswith(":") and pkg == "@macros":
		# 位于一加宏文件同级的相邻文件（如 variant 文件）：无论源码树位置如何均从此目录加载
		src = load_file(os.path.join(MACROS, label[1:]), "@macros")
	elif label.startswith(":") or label.startswith("//vendor/"):
		p, n = label_to_path(pkg, label)
		src = load_file(os.path.join(ROOT, p, n), p)
	elif label.startswith("//"):
		p, n = label_to_path(pkg, label)
		f = os.path.join(ROOT, p, n)
		if not os.path.isfile(f):
			raise RuntimeError("cannot load %s" % label)
		src = load_file(f, p)
	else:
		raise RuntimeError("cannot load %s" % label)
	for n in names:
		env[n] = src[n] if n in src else noop
	for a, n in alias.items():
		env[a] = src[n] if n in src else noop


def main():
	# 选择条件源文件所依据的配置文件（冒号分隔）：SoC 求值后的 .config（如 CONFIG_PCI_MSM 对应
	# cnss2 的 pci_qcom.c）以及一加特性开关
	for stock in (os.environ.get("STOCK_CONFIG") or "").split(":"):
		if stock and os.path.isfile(stock):
			stock_config(stock)
	# 一加宏文件所需的 OPLUS_FEATURES 与内核版本来自构建期生成的 variant 文件；
	# 此处直接注入 sun/perf 与本源码对应的 6.6 版本信息
	variant = os.path.join(MACROS, "oplus_modules_variant.bzl")
	CACHE[os.path.normpath(variant)] = {
		"bazel_support_target": [TARGET], "bazel_support_variant": [VARIANT],
		"LINUX_KERNEL_VERSION": KVER, "OPLUS_FEATURES": os.environ.get("OPLUS_FEATURES", ""),
	}
	builds = []
	for p in PKGS:
		for d, ds, fs in os.walk(os.path.join(ROOT, p)):
			ds[:] = sorted(x for x in ds if not x.startswith("."))
			if "BUILD.bazel" in fs:
				builds.append(os.path.relpath(d, ROOT))
	# 先扫描一遍收集头文件 target，以便区分模块依赖与头文件依赖
	for passno in (0, 1):
		if passno == 1:
			modules.clear()
		for pkg in builds:
			CUR["pkg"] = pkg
			for k in [k for k in CACHE if k.startswith(os.path.join(ROOT, pkg) + "/")]:
				del CACHE[k]
			try:
				load_file(os.path.join(ROOT, pkg, "BUILD.bazel"), pkg)
			except Exception as e:		# noqa: BLE001 -- 记录错误并继续处理其它 package
				if passno == 1:
					errors.append("%s: %s: %s @ %s" % (pkg, type(e).__name__, e, " <- ".join("%s:%d" % (os.path.relpath(f.filename, ROOT), f.lineno) for f in __import__("traceback").extract_tb(e.__traceback__)[-3:])))
			CACHE.pop(os.path.normpath(os.path.join(ROOT, pkg, "BUILD.bazel")), None)
	json.dump({"modules": modules, "headers": headers, "errors": errors}, open(OUT, "w"), indent=1)
	print("bzl_eval: %d BUILD files, %d modules, %d header targets, %d errors"
		% (len(builds), len(modules), len(headers), len(errors)))
	for e in errors:
		print("bzl_eval: " + e)


main()
