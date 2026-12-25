#!/usr/bin/env python3
"""vendor_fix618.py <dir>...：一加与高通 6.6 驱动源码在 6.6 -> 6.18 升级中遇到的 API 变更修复
（补充参考仓 k618_fix618.py 未覆盖部分）。对给定目录下所有 .c/.h 执行机械、幂等改写。
每条规则对应 6.6 至 6.18 之间的一项内核变更：

  platform remove        struct platform_driver.remove 返回 void（6.11）：将返回 int 的 remove 函数
                         改为 void，并去掉 return 返回值
  bin_attribute          sysfs 二进制属性 read/write 接收 const struct bin_attribute（6.13）
  proc_handler           sysctl 处理函数接收 const struct ctl_table（6.11）
  struct fd              fd.file 改为 fd_file(fd)（6.12）
  asm/unaligned.h        迁移至 linux/unaligned.h（6.12）
  strlcpy                已移除（6.8）：改用 strscpy
  pwm_apply_state        改名为 pwm_apply_might_sleep（6.8）
  kthread workers        kthread_create_worker() 不再启动线程（6.13）：改用 kthread_run_worker()
  DAI formats            SND_SOC_DAIFMT_CB{S,M}_CF{S,M} -> CB{C,P}_CF{C,P}（6.x）
  ANDROID_KABI           6.18 的 android_kabi.h 中保留字段名为 __kabi_reservedN
  no_llseek              已移除（6.12）：.llseek 置 NULL 等价
  dma-fence              移除 .fence_value_str/.timeline_value_str；__dma_fence_is_later(fence, a, b)
  compression            移除旧 crypto_comp API（6.15+）：HybridSwap zcomp 迁移至 acomp，
                         存在 scomp 时移除旧 compress 注册，scomp 流上下文分配器迁入 .streams
  snd_soc_unregister_component   现为宏（仅接 dev）：函数指针引用改为轻量包装函数
  Wi-Fi (qcacld)         OnePlus 13 专属：page_frag_cache 编码页（6.13）、set_monitor_channel 的
                         net_device（6.13）、无 link_id 的 get_tx_power
  missing includes       vmalloc/vfree、platform_device_id、devm_gpio_request：6.6 间接引入但 6.18
                         不再间接包含的头文件

输出修改过的文件统计。每条规则仅在旧形式存在时生效。
"""
import multiprocessing
import os
import re
import sys

changed = {}


def note(path, rule):
	changed.setdefault(path, set()).add(rule)


def find_body(text, start):
	"""返回从 start 起首个 '{' 开始的完整 {...} 代码块起止下标。"""
	i = text.find("{", start)
	if i < 0:
		return None
	depth = 0
	for j in range(i, len(text)):
		c = text[j]
		if c == "{":
			depth += 1
		elif c == "}":
			depth -= 1
			if depth == 0:
				return i, j
	return None


def wrap_external_remove(text, path):
	"""为 .remove 定义在外部文件（仍返回 int）的 platform_driver 生成本地 void 包装函数。"""
	for blk in re.finditer(r"^(?:static\s+)?(?:const\s+)?struct\s+platform_driver\s+\w+\s*=\s*\{.*?\n\};", text, re.S | re.M):
		m = re.search(r"\.remove\s*=\s*(\w+)\s*,", blk.group(0))
		if not m or m.group(1).startswith("k618_"):
			continue
		f = m.group(1)
		# 本文件已有定义或声明则交由 fix_platform_remove 处理——除非该函数同时赋给其它返回 int
		# 的函数指针（如 pogo_keyboard 的 client->remove = it），此时需保留原函数返回 int
		if re.search(r"\b(?:int|void)\s+(?:__exit\s+)?%s\s*\(\s*struct\s+platform_device" % re.escape(f), text) \
				and not re.search(r"->\s*\w+\s*=\s*%s\s*;" % re.escape(f), text):
			continue
		wrap = ("/* 6.18: platform_driver.remove returns void (vendor_fix618.py) */\n"
			"static void k618_remove_%s(struct platform_device *pdev)\n{\n\t(void)%s(pdev);\n}\n\n") % (f, f)
		newblk = blk.group(0).replace(m.group(0), m.group(0).replace(f, "k618_remove_" + f), 1)
		text = text.replace(blk.group(0), wrap + newblk, 1)
		note(path, "platform remove (wrapper)")
	return text


# 注释与字符串字面量，代码改写时保持原样不动
_NONCODE = re.compile(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)


def sub_code(pattern, repl, text):
	"""仅对非注释/非字符串的代码部分执行 re.sub：注释中的 "return ...;" 不是语句
	（test-57：msm_vidc remove() 注释中的 "It return immediately ... ;" 曾被连带后续代码误改）。"""
	out, pos = [], 0
	for m in _NONCODE.finditer(text):
		out.append(re.sub(pattern, repl, text[pos:m.start()]))
		out.append(m.group(0))
		pos = m.end()
	out.append(re.sub(pattern, repl, text[pos:]))
	return "".join(out)


def fix_platform_remove(text, path):
	text = wrap_external_remove(text, path)
	names = set(re.findall(r"\.remove\s*=\s*(?:__exit_p\(\s*)?(\w+)", text))
	for name in names:
		sig = re.compile(r"(static\s+)?int\s+(__exit\s+)?" + re.escape(name) +
			r"\s*\(\s*struct\s+platform_device\s*\*\s*\w*\s*\)")
		# 先处理函数原型声明
		def proto(m):
			return m.group(0).replace("int", "void", 1)
		new = []
		pos = 0
		for m in sig.finditer(text):
			end = m.end()
			rest = text[end:end + 3].lstrip()
			if rest.startswith(";"):
				new.append(text[pos:m.start()] + proto(m))
				pos = end
				continue
			body = find_body(text, end)
			if not body or text[end:body[0]].strip():
				continue
			b0, b1 = body
			inner = text[b0:b1 + 1]
			inner = sub_code(r"\breturn\s+0\s*;", "return;", inner)
			inner = sub_code(r"\breturn\s+([^;]+);", lambda r: "{ (void)(%s); return; }" % r.group(1).strip()
				if r.group(1).strip() else "return;", inner)
			new.append(text[pos:m.start()] + proto(m) + text[end:b0] + inner)
			pos = b1 + 1
			note(path, "platform remove")
		if new:
			new.append(text[pos:])
			text = "".join(new)
	return text


RULES = [
	("asm/unaligned.h", re.compile(r"#include\s*<asm/unaligned\.h>"), "#include <linux/unaligned.h>"),
	# 6.18 已移除 zpool（及 CONFIG_ZPOOL）：仅在仍启用 CONFIG_ZPOOL 时包含其头文件
	("zpool.h", re.compile(r"(?<!#ifdef CONFIG_ZPOOL\n)^#include\s*<linux/zpool\.h>[ \t]*$", re.M),
		"#ifdef CONFIG_ZPOOL\n#include <linux/zpool.h>\n#endif"),
	("strlcpy", re.compile(r"\bstrlcpy\s*\("), "strscpy("),
	("pwm_apply_state", re.compile(r"\bpwm_apply_state\s*\("), "pwm_apply_might_sleep("),
	# 6.13 起 kthread_create_worker() 不再启动线程：kthread_run_worker() 恢复原行为。
	# 未启动的 worker 会在首次任务前一直处于不可中断睡眠，每 2 分钟触发 hung task 告警（test-70）
	("kthread_run_worker", re.compile(r"\bkthread_create_worker(_on_cpu)?\s*\("), r"kthread_run_worker\1("),
	("ANDROID_KABI", re.compile(r"\bandroid_kabi_reserved(\d+)\b"), r"__kabi_reserved\1"),
	# 旧 GPIO 方向标志（6.x）：替换为 GPIOF_IN、GPIOF_OUT_INIT_LOW
	("GPIOF", re.compile(r"\bGPIOF_DIR_IN\b"), "GPIOF_IN"),
	("GPIOF", re.compile(r"\bGPIOF_DIR_OUT\b"), "GPIOF_OUT_INIT_LOW"),
	("no_llseek", re.compile(r"(\.llseek\s*=\s*)no_llseek\b"), r"\1NULL"),
	# 6.7 起 inode 时间戳改用访问器：原地更新时间戳的辅助函数改为先读出副本再写回
	("inode times", re.compile(r"\b(\w+)\(\s*&\s*(file_inode\(\s*\w+\s*\)|\w+)->i_(m|a)time\s*\)\s*;"),
		r"{ struct timespec64 __k618_t = inode_get_\3time(\2); \1(&__k618_t); inode_set_\3time_to_ts(\2, __k618_t); }"),
	# 按一加源码树相对路径引用的内核私有头文件：改为从内核源码树包含（build_vendor.sh 将其置于所有 -I 之后）
	("kernel headers", re.compile(r'#include\s*"(?:\.\./)+(kernel/(?:irq|sched|locking|time|cgroup|workqueue|rcu)/[\w./-]+\.h)"'),
		r"#include <\1>"),
	# 按一加内核树相对路径引用的 WALT 私有头文件（<../../../kernel/sched/walt/walt.h>）：改指 SoC 仓库版本
	("walt header", re.compile(r"#include\s*<(?:\.\./)+(kernel/sched/walt/walt\.h)>"), r"#include <\1>"),
	# 6.18 中 WALT 每任务数据移出 task_struct（通过 android_task_vendor_data() 获取；task 自带的
	# android_vendor_data1 仅 6 个 u64，而 WALT 结构体达 448 字节）：对齐 OnePlus 15 的 6.12 写法，
	# 避免 6.6 强制类型转换越界读取 task_struct 后续字段
	("walt task data", re.compile(r"\(\s*struct\s+walt_task_struct\s*\*\s*\)\s*([\w>.-]+?)->android_vendor_data1\b"),
		r"(struct walt_task_struct *)android_task_vendor_data(\1)"),
	# 6.8 起 check_preempt_curr() 更名为 wakeup_preempt()（参数不变且已导出）
	("wakeup_preempt", re.compile(r"\bcheck_preempt_curr\("), "wakeup_preempt("),
	# 6.9 起 root_domain 的 overload 字段更名为 overloaded
	("rd overloaded", re.compile(r"\brd->overload\b"), "rd->overloaded"),
	# 6.14 起 cfs_rq.h_nr_running 更名为 h_nr_queued（h_nr_runnable 不含延迟出队任务）
	("h_nr_queued", re.compile(r"\bh_nr_running\b"), "h_nr_queued"),
	# 扣除延迟出队后的可运行任务数：6.14 改为 h_nr_runnable（h_nr_delayed 已移除）
	("h_nr_runnable", re.compile(r"\b([\w>.-]+?)->h_nr_queued\s*-\s*\1->h_nr_delayed\b"), r"\1->h_nr_runnable"),
	# 6.18 重命名 EEVDF 记账字段：min_vruntime -> zero_vruntime，avg_vruntime/avg_load -> sum_w_vruntime/sum_weight
	("eevdf fields", re.compile(r"\b(cfs_rq|cfs)->min_vruntime\b"), r"\1->zero_vruntime"),
	("eevdf fields", re.compile(r"\b(cfs_rq|cfs)->avg_vruntime\b"), r"\1->sum_w_vruntime"),
	("eevdf fields", re.compile(r"\b(cfs_rq|cfs)->avg_load\b"), r"\1->sum_weight"),
	# 6.12 移除 dma_fence_ops 调试打印回调；6.13 起 __dma_fence_is_later 将 fence 作为首参
	("dma-fence", re.compile(r"^[ \t]*\.(?:fence|timeline)_value_str\s*=\s*\w+\s*,[ \t]*\n", re.M), ""),
	("dma-fence", re.compile(r"\b__dma_fence_is_later\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*,\s*(\w+)->ops\s*\)"),
		r"__dma_fence_is_later(\3, \1, \2)"),
	("bin_attribute", re.compile(r"(\(\s*struct\s+file\s*\*\s*\w+\s*,\s*struct\s+kobject\s*\*\s*\w+\s*,\s*)"
		r"(struct\s+bin_attribute\s*\*)"), r"\1const \2"),
	("proc_handler", re.compile(r"\(\s*struct\s+ctl_table\s*\*(\s*\w+\s*,\s*int\s+\w+\s*,\s*void\b)"),
		r"(const struct ctl_table *\1"),
]
DAIFMT = {"S": "C", "M": "P"}


def insert_top_level(text, marker, code):
	"""将 code 插入到 marker 首次出现之前、且未被任何 #if 包裹的最后一条 #include 之后。"""
	first = text.index(marker)
	at, any_at, depth = 0, 0, 0
	for x in re.finditer(r"^[ \t]*#[ \t]*(if|ifdef|ifndef|endif|include)\b.*$", text, re.M):
		if x.start() >= first:
			break
		if x.group(1) in ("if", "ifdef", "ifndef"):
			depth += 1
		elif x.group(1) == "endif":
			depth = max(depth - 1, 0)
		else:
			any_at = x.end()
			if depth == 0:
				at = x.end()
	# 头文件中的所有 #include 均在其 include guard 内：此时退而插在使用前的最后一条 #include 之后
	at = at or any_at
	return text[:at] + "\n" + code + text[at:]


def include_if(text, used, header):
	if re.search(used, text) and header not in text:
		m = list(re.finditer(r"^#include\s*[<\"].*$", text, re.M))
		if m:
			at = m[0].start()
			return text[:at] + "#include <%s>\n" % header + text[at:], True
	return text, False


# 一加 HybridSwap zram 仍沿用 6.12 之前基于旧 crypto_comp API（6.18 已移除）的 zcomp：
# 迁移至 acomp。仅限同步算法（屏蔽 CRYPTO_ALG_ASYNC，即基于 scomp 的 lz4/zstd/zstdn_o）：
# 压缩在 per-CPU stream 的本地锁下执行，不可休眠，且使用线性缓冲区（nondma 源/目的）。
ZCOMP_H = [("struct crypto_comp *tfm;", "struct crypto_acomp *tfm;\n\tstruct acomp_req *req;")]
ZCOMP_C = [
	("#include <linux/crypto.h>\n", "#include <linux/crypto.h>\n#include <crypto/acompress.h>\n"),
	("\tif (!IS_ERR_OR_NULL(zstrm->tfm))\n\t\tcrypto_free_comp(zstrm->tfm);",
	 "\tif (zstrm->req)\n\t\tacomp_request_free(zstrm->req);\n\tzstrm->req = NULL;\n"
	 "\tif (!IS_ERR_OR_NULL(zstrm->tfm))\n\t\tcrypto_free_acomp(zstrm->tfm);"),
	("\tzstrm->tfm = crypto_alloc_comp(comp->name, 0, 0);",
	 "\tzstrm->tfm = crypto_alloc_acomp(comp->name, 0, CRYPTO_ALG_ASYNC);\n"
	 "\tzstrm->req = IS_ERR_OR_NULL(zstrm->tfm) ? NULL : acomp_request_alloc(zstrm->tfm);"),
	("if (IS_ERR_OR_NULL(zstrm->tfm) || !zstrm->buffer) {", "if (IS_ERR_OR_NULL(zstrm->tfm) || !zstrm->req || !zstrm->buffer) {"),
	("crypto_has_comp(comp, 0, 0)", "crypto_has_acomp(comp, 0, CRYPTO_ALG_ASYNC)"),
]
ZCOMP_RX = [
	(re.compile(r"return\s+crypto_comp_compress\(\s*zstrm->tfm\s*,\s*src\s*,\s*PAGE_SIZE\s*,\s*zstrm->buffer\s*,\s*dst_len\s*\)\s*;"),
	 "acomp_request_set_callback(zstrm->req, 0, NULL, NULL);\n"
	 "\tacomp_request_set_src_nondma(zstrm->req, src, PAGE_SIZE);\n"
	 "\tacomp_request_set_dst_nondma(zstrm->req, zstrm->buffer, *dst_len);\n"
	 "\t{\n\t\tint ret = crypto_acomp_compress(zstrm->req);\n\n"
	 "\t\t*dst_len = zstrm->req->dlen;\n\t\treturn ret;\n\t}"),
	(re.compile(r"return\s+crypto_comp_decompress\(\s*zstrm->tfm\s*,\s*src\s*,\s*src_len\s*,\s*dst\s*,\s*&dst_len\s*\)\s*;"),
	 "acomp_request_set_callback(zstrm->req, 0, NULL, NULL);\n"
	 "\tacomp_request_set_src_nondma(zstrm->req, src, src_len);\n"
	 "\tacomp_request_set_dst_nondma(zstrm->req, dst, dst_len);\n"
	 "\treturn crypto_acomp_decompress(zstrm->req);"),
]


def fix_zcomp(path, text):
	if not re.search(r"hybridswap[^/]*/zcomp\.[ch]$", path):
		return text
	for old, new in (ZCOMP_H if path.endswith(".h") else ZCOMP_C):
		if old in text and new not in text:
			text = text.replace(old, new)
			note(path, "zcomp on acomp")
	if path.endswith(".c"):
		for rx, new in ZCOMP_RX:
			text2 = rx.sub(new, text)
			if text2 != text:
				note(path, "zcomp on acomp")
				text = text2
	return text


def fix_comp_alg(path, text):
	"""同时以旧方式（crypto_alg 的 cra_u.compress，6.18 已移除）与 scomp 注册的压缩算法：
	仅保留 scomp 注册，并将每流上下文分配/释放函数迁入 6.18 的 .streams（去掉未使用的 tfm 参数）。"""
	if "struct scomp_alg" not in text or "coa_compress" not in text:
		return text
	for m in list(re.finditer(r"static\s+struct\s+crypto_alg\s+(\w+)\s*=\s*\{.*?\n\};\n", text, re.S)):
		if "coa_compress" not in m.group(0):
			continue
		name = m.group(1)
		text = text.replace(m.group(0), "/* 6.18: the legacy compress registration of %s removed (vendor_fix618.py) */\n" % name)
		text = re.sub(r"\bcrypto_register_alg\(\s*&%s\s*\)" % name, "0", text)
		text = re.sub(r"\bcrypto_unregister_alg\(\s*&%s\s*\)\s*;" % name, ";", text)
		note(path, "legacy compress alg")
	am = re.search(r"\.alloc_ctx\s*=\s*(\w+)\s*,", text)
	fm = re.search(r"\.free_ctx\s*=\s*(\w+)\s*,", text)
	if am and fm and re.search(r"void\s*\*\s*%s\s*\(\s*struct\s+crypto_scomp\s*\*" % am.group(1), text):
		a, f = am.group(1), fm.group(1)
		wrappers = ("static void *k618_%s(void)\n{\n\treturn %s(NULL);\n}\n\n"
			"static void k618_%s(void *ctx)\n{\n\t%s(NULL, ctx);\n}\n\n") % (a, a, f, f)
		text = text.replace(am.group(0), ".streams = {\n\t\t.alloc_ctx = k618_%s,\n\t\t.free_ctx = k618_%s,\n\t}," % (a, f), 1)
		text = text.replace(fm.group(0), "", 1)
		sm = re.search(r"static\s+struct\s+scomp_alg\s+\w+\s*=", text)
		text = text[:sm.start()] + wrappers + text[sm.start():]
		note(path, "scomp streams")
	return text


def balanced_args(text, start):
	"""解析位于 start 处的 '(' 所对应调用的顶层参数：返回 (参数字符串列表, 结束下标)。"""
	depth, args, cur, i = 0, [], [], start
	while i < len(text):
		c = text[i]
		if c == "(":
			depth += 1
			if depth == 1:
				i += 1
				continue
		elif c == ")":
			depth -= 1
			if depth == 0:
				args.append("".join(cur))
				return args, i + 1
		elif c == "," and depth == 1:
			args.append("".join(cur))
			cur = []
			i += 1
			continue
		cur.append(c)
		i += 1
	return None, start


def fix_assign_str(path, text):
	"""6.10 起 __assign_str(dst) 仅接收目标字段名（源表达式由 __string() 提供）。"""
	out, pos = [], 0
	for m in re.finditer(r"\b__assign_str\s*\(", text):
		if m.start() < pos:
			continue
		args, end = balanced_args(text, m.end() - 1)
		if not args or len(args) < 2:
			continue
		out.append(text[pos:m.start()] + "__assign_str(%s)" % args[0].strip())
		pos = end
	if not out:
		return text
	note(path, "__assign_str")
	return "".join(out) + text[pos:]


def const_param(text, names, pattern, repl):
	"""在指定函数名的定义与原型声明的参数列表中，执行 pattern -> repl 替换。"""
	for name in names:
		rx = re.compile(r"(\b%s\s*\()([^;{)]*\))" % re.escape(name))
		text = rx.sub(lambda m: m.group(1) + re.sub(pattern, repl, m.group(2)), text)
	return text


def fix_callbacks(path, text):
	orig = text
	# 6.11 起 bus_type.match 接收 const struct device_driver
	names = set(re.findall(r"\.match\s*=\s*(\w+)\s*,", text))
	text = const_param(text, names, r"(?<!const )\bstruct\s+device_driver\s*\*", "const struct device_driver *")
	# 6.11 起 snd_soc_dai_ops 中 set_channel_map 的 slot 数组与 get_channel_map 的 dai 均为 const：
	# 在结构体前各生成一个新签名包装函数转发给原实现
	for op, wrap in (("set_channel_map",
			"static int k618_%(f)s(struct snd_soc_dai *dai, unsigned int tx_num, const unsigned int *tx_slot,\n"
			"\t\tunsigned int rx_num, const unsigned int *rx_slot)\n{\n"
			"\treturn %(f)s(dai, tx_num, (unsigned int *)tx_slot, rx_num, (unsigned int *)rx_slot);\n}\n\n"),
			("get_channel_map",
			"static int k618_%(f)s(const struct snd_soc_dai *dai, unsigned int *tx_num, unsigned int *tx_slot,\n"
			"\t\tunsigned int *rx_num, unsigned int *rx_slot)\n{\n"
			"\treturn %(f)s((struct snd_soc_dai *)dai, tx_num, tx_slot, rx_num, rx_slot);\n}\n\n")):
		for f in set(re.findall(r"\.%s\s*=\s*(\w+)\s*," % op, text)):
			if f.startswith("k618_"):
				continue
			m = re.search(r"^static\s+(?:const\s+)?struct\s+snd_soc_dai_ops\b", text, re.M)
			if not m:
				continue
			text = text[:m.start()] + wrap % {"f": f} + text[m.start():]
			text = re.sub(r"(\.%s\s*=\s*)%s\s*," % (op, re.escape(f)), r"\1k618_%s," % f, text)
	if text != orig:
		note(path, "const callbacks")
	return text


# 6.17 移除 devm_gpio_request()：改用 gpio_request() 配合 devres 清理回调实现
DEVM_GPIO = (
	"\n/* 6.18: devm_gpio_request() is gone (vendor_fix618.py) */\n"
	"static void k618_devm_gpio_free(void *gpio)\n{\n\tgpio_free((unsigned long)gpio);\n}\n\n"
	"static int k618_devm_gpio_request(struct device *dev, unsigned int gpio, const char *label)\n{\n"
	"\tint rc = gpio_request(gpio, label);\n\n\tif (rc)\n\t\treturn rc;\n"
	"\treturn devm_add_action_or_reset(dev, k618_devm_gpio_free, (void *)(unsigned long)gpio);\n}\n")


# 6.18 的 kernel/sched/sched.h 已自带、但一加 6.6 文件自行复制了一份的函数
SCHED_H_FUNCS = ("css_tg", "uclamp_bucket_id")


def fix_hrtimer_expr(path, text):
	"""将 hrtimer_init(T, C, M); T.function = <任意表达式>; 改写为 hrtimer_setup(T, <expr>, C, M);
	（参考仓 k618_fix618 仅支持纯标识符，否则回退为文件内唯一 hrtimer 回调：导致触控驱动从函数表取
	每指定时器回调时被错配）。"""
	out, pos = [], 0
	for m in re.finditer(r"\bhrtimer_init\(\s*([^,;]+?)\s*,\s*([^,;]+?)\s*,\s*([^,;)]+?)\s*\);", text):
		if m.start() < pos:
			continue
		t = m.group(1)
		# 按 token 匹配定时器表达式（忽略空白差异）：datarmnet-ext 生成源码常在 "&X.\nY" 处换行，
		# 精确字符串匹配会漏掉（导致 rmnet_mem 与 rmnet_shs 定时器无回调："WARNING: ... __hrtimer_setup"，test-46）
		tok = re.findall(r"\w+|[^\w\s]", t)
		amp = tok[:1] == ["&"]
		lhs = r"\s*".join(re.escape(x) for x in (tok[1:] if amp else tok)) + (r"\s*\.\s*" if amp else r"\s*->\s*")
		a = re.compile(r"\s*" + lhs + r"function\s*=\s*([^;]+?)\s*;").match(text, m.end())
		if not a:
			# 在循环中初始化定时器数组、之后再按下标赋回调的场景（如充电 ufcs_timer.c）：
			# 使用 6.18 提供的占位回调而非 NULL（否则每个都会触发 WARN）
			if re.search(r"\[\s*\w+\s*\]\s*$", t):
				out.append(text[pos:m.start()] + "hrtimer_setup(%s, hrtimer_dummy_timeout, %s, %s);"
					% (t, m.group(2), m.group(3)))
				pos = m.end()
			continue		# 若紧随其后无赋值则留给 k618_fix618 处理
		out.append(text[pos:m.start()] + "hrtimer_setup(%s, %s, %s, %s);" % (t, a.group(1), m.group(2), m.group(3)))
		pos = a.end()
	if not out:
		return text
	note(path, "hrtimer_setup")
	return "".join(out) + text[pos:]


def required_literal(pattern):
	"""提取正则必需的最长标识符字面量（>=5 字符，位于分组/字符类/转义之外且不受量词修饰）：
	不含该字面量的文件必然无法匹配，可直接跳过以提速（否则以字符类开头的未锚定正则会对每个文件的
	每个位置回溯，使厂商树预处理从约 9 分钟涨到约 21 分钟）。"""
	best, depth, i, cls = "", 0, 0, False
	while i < len(pattern):
		c = pattern[i]
		if c == "\\":
			i += 2
			continue
		if cls:
			cls = c != "]"
		elif c == "[":
			cls = True
		elif c == "(":
			depth += 1
		elif c == ")":
			depth -= 1
		elif depth == 0 and (c.isalpha() or c == "_"):
			j = i
			while j < len(pattern) and (pattern[j].isalnum() or pattern[j] == "_"):
				j += 1
			run = pattern[i:j]
			if j < len(pattern) and pattern[j] in "?*{":
				run = run[:-1]		# 末尾字符是可选的
			if len(run) >= 5 and len(run) > len(best):
				best = run
			i = j
			continue
		elif c == "|" and depth == 0:
			return ""		# 顶层存在分支选择：无必现字面量
		i += 1
	return best


RULE_LITERALS = [required_literal(rx.pattern) for _n, rx, _r in RULES]


# Wi-Fi：OnePlus 13 自带 qcacld（OnePlus 15 版本已内置 LINUX_VERSION_CODE 条件编译）
QDF_DRAIN_OLD = ("void __qdf_frag_cache_drain(qdf_frag_cache_t *pf_cache)\n{\n\tstruct page *page;\n\n"
	"\tif (!pf_cache->va)\n\t\treturn;\n\n\tpage  = virt_to_page(pf_cache->va);\n"
	"\t__page_frag_cache_drain(page, pf_cache->pagecnt_bias);\n\tmemset(pf_cache, 0, sizeof(*pf_cache));\n}\n")
QDF_DRAIN_NEW = ("void __qdf_frag_cache_drain(qdf_frag_cache_t *pf_cache)\n{\n"
	"\t/* 6.13: the cache keeps an encoded page, not .va; the kernel drains it (vendor_fix618.py) */\n"
	"\tpage_frag_cache_drain(pf_cache);\n\tmemset(pf_cache, 0, sizeof(*pf_cache));\n}\n")
SET_MON_CH_OLD = ("static int wlan_hdd_cfg80211_set_mon_ch(struct wiphy *wiphy,\n"
	"\t\t\t\t       struct cfg80211_chan_def *chandef)\n{")
SET_MON_CH_NEW = ("static int wlan_hdd_cfg80211_set_mon_ch(struct wiphy *wiphy,\n"
	"\t\t\t\t       struct net_device *dev,\t/* 6.13 (vendor_fix618.py) */\n"
	"\t\t\t\t       struct cfg80211_chan_def *chandef)\n{")
GET_TXPOWER_CALL = "return wlan_hdd_cfg80211_get_txpower(wiphy, wdev, link_id, dbm);"
HDD_WIPHY_LOCK_OLD = ("#else\n"
	"static inline void hdd_wiphy_lock(struct wiphy *wiphy, struct wireless_dev *dev_ptr)\n"
	"{\n\twiphy_lock(wiphy);\n}\n\n"
	"static inline void hdd_wiphy_unlock(struct wiphy *wiphy, struct wireless_dev *dev_ptr)\n"
	"{\n\twiphy_unlock(wiphy);\n}\n"
	"#endif\n")
HDD_WIPHY_LOCK_NEW = ("#else\n"
	"/* 6.7+: callers like wlan_hdd_hostapd pass (NULL, dev->ieee80211_ptr) (vendor_fix618.py) */\n"
	"static inline void hdd_wiphy_lock(struct wiphy *wiphy, struct wireless_dev *dev_ptr)\n"
	"{\n\tif (wiphy)\n\t\twiphy_lock(wiphy);\n\telse if (dev_ptr && dev_ptr->wiphy)\n\t\twiphy_lock(dev_ptr->wiphy);\n}\n\n"
	"static inline void hdd_wiphy_unlock(struct wiphy *wiphy, struct wireless_dev *dev_ptr)\n"
	"{\n\tif (wiphy)\n\t\twiphy_unlock(wiphy);\n\telse if (dev_ptr && dev_ptr->wiphy)\n\t\twiphy_unlock(dev_ptr->wiphy);\n}\n"
	"#endif\n")


def fix_qcacld(path, text):
	"""适配 OnePlus 13 qcacld 遇到的 6.7+/6.13+ 变更：6.7+ 的 hdd_wiphy_lock/unlock(NULL, wdev)、
	struct page_frag_cache 移除 .va（改为编码页，改调 page_frag_cache_drain()）、cfg80211 的
	set_monitor_channel 新增 net_device 参数，以及 tp_fix.py 的 get_tx_power 包装多传了本版驱动
	不支持的 link_id（本版早于 MLO TX power，每个接口仅单一值）。"""
	if path.endswith("/core/hdd/inc/wlan_hdd_main.h") and HDD_WIPHY_LOCK_OLD in text:
		text = text.replace(HDD_WIPHY_LOCK_OLD, HDD_WIPHY_LOCK_NEW)
		note(path, "hdd_wiphy_lock null wiphy")
	if path.endswith("/qdf/linux/src/qdf_nbuf_frag.c") and QDF_DRAIN_OLD in text and "encoded_page" not in text:
		text = text.replace(QDF_DRAIN_OLD, QDF_DRAIN_NEW)
		note(path, "page_frag_cache drain")
	if path.endswith("/core/hdd/src/wlan_hdd_cfg80211.c"):
		if SET_MON_CH_OLD in text and "KERNEL_VERSION(6, 13, 0)" not in text:
			text = text.replace(SET_MON_CH_OLD, SET_MON_CH_NEW)
			note(path, "set_monitor_channel net_device")
		if GET_TXPOWER_CALL in text:
			h = os.path.join(os.path.dirname(path), "..", "inc", "wlan_hdd_power.h")
			try:
				decls = re.findall(r"int wlan_hdd_cfg80211_get_txpower\(([^)]*)\);", open(h, encoding="utf-8", errors="surrogateescape").read())
			except OSError:
				decls = []
			if decls and not any("link_id" in d for d in decls):
				text = text.replace(GET_TXPOWER_CALL, "return wlan_hdd_cfg80211_get_txpower(wiphy, wdev, dbm);\t/* no link id here (vendor_fix618.py) */")
				note(path, "get_tx_power link id")
	return text


def fix(path):
	try:
		text = open(path, encoding="utf-8", errors="surrogateescape").read()
	except OSError:
		return
	orig = text
	text = fix_zcomp(path, text)
	text = fix_comp_alg(path, text)
	for (name, rx, repl), lit in zip(RULES, RULE_LITERALS):
		if lit and lit not in text:
			continue		# 必现字面量缺失，不可能匹配
		text2 = rx.sub(repl, text)
		if text2 != text:
			note(path, name)
			text = text2
	text2 = re.sub(r"\bSND_SOC_DAIFMT_CB([SM])_CF([SM])\b",
		lambda m: "SND_SOC_DAIFMT_CB%s_CF%s" % (DAIFMT[m.group(1)], DAIFMT[m.group(2)]), text)
	if text2 != text:
		note(path, "DAI formats")
		text = text2
	# 6.8 起移除了 capacity_orig_of()（kernel/sched/sched.h 中原为 rq->cpu_capacity_orig，即 6.6
	# update_cpu_capacity() 所设的 arch_scale_cpu_capacity()）：在无其它定义的文件中直接替换为后者
	# （WALT 自带的 kernel/sched/walt/walt.h 有考虑温控上限的独立实现；include/linux/sched/walt.h 则无）
	if "capacity_orig_of(" in text \
			and not re.search(r'#include\s*["<][^">]*walt/walt\.h|#include\s*"walt\.h"', text) \
			and not re.search(r"\bcapacity_orig_of\s*\(\s*int\b|define\s+capacity_orig_of\b", text):
		text2 = re.sub(r"(?<![\w.>])capacity_orig_of\(", "arch_scale_cpu_capacity(", text)
		if text2 != text:
			note(path, "capacity_orig_of")
			text = text2
	# struct fd：.file 与 .flags 变更
	for var in set(re.findall(r"\bstruct\s+fd\s+(\w+)", text)):
		text2 = re.sub(r"\b%s\.file\b" % re.escape(var), "fd_file(%s)" % var, text)
		# 6.12 起标志位存放在 .word 低位：改写 FDPUT_POS_UNLOCK 等读写
		text2 = re.sub(r"\b%s\.flags(\s*(?:\|=|&=?)\s*~?\s*FDPUT_)" % re.escape(var), r"%s.word\1" % var, text2)
		if text2 != text:
			note(path, "struct fd")
			text = text2
	# 6.12 ACK 移除 android_vh_page_should_be_protected 的 u64 *data 参数；一加回调本就未使用它
	text2 = re.sub(r"(s8\s+priority\s*,\s*)u64\s*\*\s*\w+\s*,(\s*int\s*\*\s*should_protect)", r"\1\2", text)
	if text2 != text:
		note(path, "page_should_be_protected hook")
		text = text2
	# 6.16 移除 blk_rq_map_kern() 的 request_queue 参数：(q, rq, buf, len, gfp) -> (rq, ...)
	text2 = re.sub(r"\bblk_rq_map_kern\(\s*[\w>.-]+\s*,(\s*[\w>.-]+\s*,[^,;()]+,[^,;()]+,[^,;()]+\))",
		r"blk_rq_map_kern(\1", text)
	if text2 != text:
		note(path, "blk_rq_map_kern")
		text = text2
	# 6.x 从 ufshci.h 移除 UTP_CMD_TYPE_DEV_MANAGE（设备命令归入 UFS_STORAGE）：补回原常量值
	if "UTP_CMD_TYPE_DEV_MANAGE" in text and "define UTP_CMD_TYPE_DEV_MANAGE" not in text:
		text = re.sub(r"(\A(?:.*\n)*?#include\s*[<\"].*\n)",
			r"\1#ifndef UTP_CMD_TYPE_DEV_MANAGE\n#define UTP_CMD_TYPE_DEV_MANAGE 0x2\t/* gone from ufshci.h (vendor_fix618.py) */\n#endif\n",
			text, count=1)
		note(path, "UTP_CMD_TYPE_DEV_MANAGE")
	# 6.x 移除 cpufreq_get_policy()：通过 cpufreq_cpu_get()/cpufreq_cpu_put() 拷贝 CPU policy（供 game_opt）
	if re.search(r"\bcpufreq_get_policy\s*\(", text) and "k618_cpufreq_get_policy" not in text \
			and not re.search(r"^\w[^;]*\bcpufreq_get_policy\s*\([^;]*\)\s*\{", text, re.M):
		text = re.sub(r"\bcpufreq_get_policy\s*\(", "k618_cpufreq_get_policy(", text)
		text = insert_top_level(text, "k618_cpufreq_get_policy(",
			"/* 6.x: cpufreq_get_policy() is gone (vendor_fix618.py) */\n"
			"static int k618_cpufreq_get_policy(struct cpufreq_policy *policy, unsigned int cpu)\n{\n"
			"\tstruct cpufreq_policy *p = cpufreq_cpu_get(cpu);\n\n"
			"\tif (!p)\n\t\treturn -EINVAL;\n\tmemcpy(policy, p, sizeof(*policy));\n"
			"\tcpufreq_cpu_put(p);\n\treturn 0;\n}\n")
		note(path, "cpufreq_get_policy")
	# 6.13 起 file->f_path 为 const
	text2 = re.sub(r"(?<!const )\bstruct\s+path\s*\*\s*(\w+)\s*=\s*(&\s*\(?[^;]*->\s*f_path\s*\)?\s*;)",
		r"const struct path *\1 = \2", text)
	if text2 != text:
		note(path, "const f_path")
		text = text2
	# 头文件中也使用 wakeup_source（如指纹驱动 wakelock.h）：补充 <linux/device.h>
	if path.endswith(".h") and re.search(r"\bwakeup_source_(?:add|remove|create|register)\s*\(", text) \
			and "linux/device.h" not in text and "pm_wakeup.h" not in text:
		text, did = include_if(text, r".", "linux/device.h")
		if did:
			note(path, "include linux/device.h")
	# GPIO_DYNAMIC_BASE 移出公共头文件（6.x；gpiolib.h 中仍为 512）且 6.18 移除 GPIOF_INIT_LOW/HIGH：
	# 在仍引用它们的文件（如一加相机马达驱动）中补回旧值
	for name, val in (("GPIO_DYNAMIC_BASE", "512"), ("GPIOF_INIT_LOW", "(0 << 1)"), ("GPIOF_INIT_HIGH", "(1 << 1)")):
		if re.search(r"\b%s\b" % name, text) and not re.search(r"#\s*define\s+%s\b" % name, text):
			text = insert_top_level(text, name, "#ifndef %s\n#define %s %s\t/* gone in 6.18 (vendor_fix618.py) */\n#endif\n"
				% (name, name, val))
			note(path, name)
	# 6.12 起 try_to_free_mem_cgroup_pages() 新增 swappiness 指针参数（传 NULL 表示沿用 memcg 默认）；
	# 同时删除文件内手写的旧 extern 声明（linux/swap.h 已有）
	if "try_to_free_mem_cgroup_pages" in text:
		text2 = re.sub(r"^[ \t]*extern\s+unsigned\s+long\s+try_to_free_mem_cgroup_pages\s*\([^;]*\)\s*;[ \t]*\n", "",
			text, flags=re.M)
		out, i = [], 0
		for m in re.finditer(r"\btry_to_free_mem_cgroup_pages\s*\(", text2):
			j, depth, commas = m.end(), 1, 0
			while j < len(text2) and depth:
				c = text2[j]
				depth += c == "("
				depth -= c == ")"
				commas += c == "," and depth == 1
				j += 1
			# 仅改写旧 4 参调用（带类型的定义或声明跳过）
			if commas == 3 and not re.search(r"\bstruct\s+mem_cgroup\s*\*", text2[m.end():j]):
				out.append(text2[i:j - 1] + ", NULL)")
				i = j
		text2 = "".join(out) + text2[i:]
		if text2 != text:
			note(path, "try_to_free_mem_cgroup_pages")
			text = text2
	# 6.11 起总线 match 回调接收 const driver：对应总线的 to_<x>_driver() 辅助函数也需接收 const
	# （如高通 soundwire：swr_device_match -> to_swr_driver，container_of 会去掉 const）
	text2 = re.sub(r"(static\s+inline\s+struct\s+\w+\s*\*\s*to_\w+_driver\s*\()\s*struct\s+device_driver\s*\*",
		r"\1const struct device_driver *", text)
	if text2 != text:
		note(path, "const to_*_driver")
		text = text2
	# 6.12 起 thermal 核心改用 trip descriptor：tz->trips[i] 变为 struct thermal_trip_desc（.trip 为原 trip），
	# 每个 trip 各自维护 thermal_instances/trip_node（原 tz 级 thermal_instances/tz_node 已移除），
	# 且 __thermal_zone_get_trip() 已移除（供 oplus_ipa_thermal）
	if re.search(r"->thermal_instances\s*,\s*tz_node|__thermal_zone_get_trip\s*\(|struct\s+thermal_trip\s*\*\s*\w+\s*=\s*&\s*\w+->trips\[", text):
		text = re.sub(r"(struct\s+thermal_trip\s*\*\s*\w+\s*=\s*&\s*\w+->trips\[[^\];]+\])(\s*;)", r"\1.trip\2", text)
		text = re.sub(r"\blist_for_each_entry\(\s*(\w+)\s*,\s*&\s*(\w+)->thermal_instances\s*,\s*tz_node\s*\)",
			r"k618_for_each_tz_instance(\2, \1)", text)
		if "__thermal_zone_get_trip" in text and "k618_thermal_zone_get_trip" not in text:
			text = re.sub(r"\b__thermal_zone_get_trip\s*\(", "k618_thermal_zone_get_trip(", text)
		marker = "k618_for_each_tz_instance" if "k618_for_each_tz_instance" in text else "k618_thermal_zone_get_trip"
		if "define k618_for_each_tz_instance" not in text:
			text = insert_top_level(text, marker,
				"/* 6.12+ thermal core: trip descriptors (vendor_fix618.py) */\n"
				"#define k618_for_each_tz_instance(tz, inst) \\\n"
				"\tfor (struct thermal_trip_desc *__k618_td = (tz)->trips; \\\n"
				"\t     __k618_td - (tz)->trips < (tz)->num_trips; __k618_td++) \\\n"
				"\t\tlist_for_each_entry(inst, &__k618_td->thermal_instances, trip_node)\n"
				"static inline int k618_thermal_zone_get_trip(struct thermal_zone_device *tz, int id,\n"
				"\t\tstruct thermal_trip *trip)\n{\n"
				"\tif (!tz || id < 0 || id >= tz->num_trips || !trip)\n\t\treturn -EINVAL;\n"
				"\t*trip = tz->trips[id].trip;\n\treturn 0;\n}\n")
		note(path, "thermal trip descriptors")
	# 6.13 起 init_dummy_netdev() 变为 static（改用 alloc_netdev_dummy() 动态分配）：IPA 与 Wi-Fi
	# 将其内嵌于结构体中（仅用于 NAPI），此处直接对内嵌结构做同等初始化
	if re.search(r"\binit_dummy_netdev\s*\(", text) and "k618_init_dummy_netdev" not in text \
			and not re.search(r"^\w[^;]*\binit_dummy_netdev\s*\([^;]*\)\s*\{", text, re.M):
		text = re.sub(r"\binit_dummy_netdev\s*\(", "k618_init_dummy_netdev(", text)
		text = insert_top_level(text, "k618_init_dummy_netdev(",
			"/* 6.13+: init_dummy_netdev() is not exported; a NAPI-only dummy (vendor_fix618.py) */\n"
			"#ifndef K618_INIT_DUMMY_NETDEV\n#define K618_INIT_DUMMY_NETDEV\n"
			"static inline int k618_init_dummy_netdev(struct net_device *dev)\n{\n"
			"\tmemset(dev, 0, sizeof(*dev));\n"
			"\tINIT_LIST_HEAD(&dev->napi_list);\n\tINIT_LIST_HEAD(&dev->unreg_list);\n"
			"\tINIT_LIST_HEAD(&dev->close_list);\n\tINIT_LIST_HEAD(&dev->link_watch_list);\n"
			"\tINIT_LIST_HEAD(&dev->ptype_all);\n\tINIT_LIST_HEAD(&dev->ptype_specific);\n"
			"\tmutex_init(&dev->lock);\n\tdev_net_set(dev, &init_net);\n"
			"\tdev->reg_state = NETREG_DUMMY;\n"
			"\tset_bit(__LINK_STATE_PRESENT, &dev->state);\n\tset_bit(__LINK_STATE_START, &dev->state);\n"
			"\treturn 0;\n}\n#endif\n")
		note(path, "init_dummy_netdev")
	# 6.x 中 linux/sched.h 已定义 struct sched_param：删去文件内重复定义（如相机 request manager）
	text2 = re.sub(r"^struct\s+sched_param\s*\{[^}]*\};[ \t]*\n", "/* 6.x: struct sched_param is linux/sched.h's (vendor_fix618.py) */\n",
		text, flags=re.M)
	if text2 != text:
		note(path, "sched_param")
		text = text2
	# 6.9+ 移除 blkdev_get_by_dev()/blkdev_put()：改由 bdev_file_open_by_dev() 返回 struct file，
	# 释放时 fput（与内核 zram 一致）。按 bdev 缓存已打开的 file（供 HybridSwap）
	if re.search(r"\bblkdev_get_by_dev\s*\(", text) and "k618_blkdev_get_by_dev" not in text:
		text = re.sub(r"\bblkdev_get_by_dev\s*\(", "k618_blkdev_get_by_dev(", text)
		text = re.sub(r"\bblkdev_put\s*\(", "k618_blkdev_put(", text)
		# 6.10+ set_blocksize() 接收打开的 struct file：复用本垫片为该 bdev 打开的 file
		text = re.sub(r"\bset_blocksize\s*\(", "k618_set_blocksize(", text)
		marker = "k618_blkdev_put(" if text.find("k618_blkdev_put(") != -1 and \
			text.find("k618_blkdev_put(") < text.find("k618_blkdev_get_by_dev(") else "k618_blkdev_get_by_dev("
		text = insert_top_level(text, marker,
			"/* 6.9+: block devices are opened as files (vendor_fix618.py) */\n"
			"static struct file *k618_bdev_files[8];\n"
			"static struct block_device *k618_blkdev_get_by_dev(dev_t dev, unsigned int mode, void *holder,\n"
			"\t\tconst struct blk_holder_ops *hops)\n{\n"
			"\tstruct file *f = bdev_file_open_by_dev(dev, (__force blk_mode_t)mode, holder, hops);\n"
			"\tint i;\n\n\tif (IS_ERR(f))\n\t\treturn ERR_CAST(f);\n"
			"\tfor (i = 0; i < ARRAY_SIZE(k618_bdev_files); i++)\n"
			"\t\tif (!k618_bdev_files[i]) {\n\t\t\tk618_bdev_files[i] = f;\n\t\t\treturn file_bdev(f);\n\t\t}\n"
			"\tfput(f);\n\treturn ERR_PTR(-EMFILE);\n}\n\n"
			"static void k618_blkdev_put(struct block_device *bdev, void *holder)\n{\n\tint i;\n\n"
			"\tfor (i = 0; i < ARRAY_SIZE(k618_bdev_files); i++)\n"
			"\t\tif (k618_bdev_files[i] && file_bdev(k618_bdev_files[i]) == bdev) {\n"
			"\t\t\tfput(k618_bdev_files[i]);\n\t\t\tk618_bdev_files[i] = NULL;\n\t\t\treturn;\n\t\t}\n}\n\n"
			"static int __maybe_unused k618_set_blocksize(struct block_device *bdev, int size)\n{\n\tint i;\n\n"
			"\tfor (i = 0; i < ARRAY_SIZE(k618_bdev_files); i++)\n"
			"\t\tif (k618_bdev_files[i] && file_bdev(k618_bdev_files[i]) == bdev)\n"
			"\t\t\treturn set_blocksize(k618_bdev_files[i], size);\n"
			"\treturn -EINVAL;\n}\n")
		note(path, "blkdev_get_by_dev")
	# 6.15 起 attribute_group.bin_attrs 存放 const 指针：对应数组改为 const
	names = set(re.findall(r"\.bin_attrs\s*=\s*(\w+)\s*,", text))
	for nm in names:
		text2 = re.sub(r"\bstatic\s+struct\s+bin_attribute\s*\*\s*%s\s*\[\]" % re.escape(nm),
			"static const struct bin_attribute *const %s[]" % nm, text)
		if text2 != text:
			note(path, "const bin_attrs")
			text = text2
	# 6.18 起 alarm 回调返回 void（enum alarmtimer_restart 已移除）。一加/高通全部回调均返回
	# ALARMTIMER_NORESTART，不通过返回值重新武装
	if "enum alarmtimer_restart" in text and "ALARMTIMER_RESTART;" not in text:
		text = re.sub(r"\benum\s+alarmtimer_restart\b", "void", text)
		text = re.sub(r"\breturn\s+ALARMTIMER_NORESTART\s*;", "return;", text)
		note(path, "alarm callbacks void")
	# 6.16 移除 NR_BOUNCE（已无 bounce buffering）：本机统计恒为 0 页
	text2 = re.sub(r"\b(?:global_)?zone_page_state\(\s*(?:\w+\s*,\s*)?NR_BOUNCE\s*\)", "0UL", text)
	if text2 != text:
		note(path, "NR_BOUNCE")
		text = text2
	# 6.16 移除 dma_buf_get_each()：改用导出的迭代器遍历同一链表，回调期间持有每个 buffer 引用；
	# android16-6.12 的 get_dmabuf_debugfs_data() 同理（供 mm_osvelte 的 sys-dmabuf 及低内存监控）
	text2 = re.sub(r"\bget_dmabuf_debugfs_data\s*\(", "dma_buf_get_each(", text)
	if text2 != text:
		note(path, "get_dmabuf_debugfs_data")
		text = text2
	if re.search(r"\bdma_buf_get_each\s*\(", text) and "k618_dma_buf_get_each" not in text:
		text = re.sub(r"\bdma_buf_get_each\s*\(", "k618_dma_buf_get_each(", text)
		first = text.index("k618_dma_buf_get_each(")
		at, depth = 0, 0
		for x in re.finditer(r"^[ \t]*#[ \t]*(if|ifdef|ifndef|endif|include)\b.*$", text, re.M):
			if x.start() >= first:
				break
			if x.group(1) in ("if", "ifdef", "ifndef"):
				depth += 1
			elif x.group(1) == "endif":
				depth = max(depth - 1, 0)
			elif depth == 0:
				at = x.end()
		text = (text[:at] + "\n/* 6.16: dma_buf_get_each() is gone (vendor_fix618.py) */\n"
			"static int k618_dma_buf_get_each(int (*cb)(const struct dma_buf *, void *), void *priv)\n{\n"
			"\tstruct dma_buf *b;\n\tint ret = 0;\n\n"
			"\tfor (b = dma_buf_iter_begin(); b; b = dma_buf_iter_next(b)) {\n"
			"\t\tret = cb(b, priv);\n\t\tif (ret) {\n\t\t\tdma_buf_put(b);\n\t\t\tbreak;\n\t\t}\n\t}\n"
			"\treturn ret;\n}\n" + text[at:])
		if "MODULE_IMPORT_NS" not in text or "DMA_BUF" not in text:
			text += '\nMODULE_IMPORT_NS("DMA_BUF");\n'
		note(path, "dma_buf_get_each")
	# 6.18 中 v4l2_fh_add()/v4l2_fh_del() 接收 file 仅用于设置或清空其 private_data：自行维护
	# private_data 的驱动（如视频 msm_vidc）传入临时 file 即可维持原行为
	if re.search(r"\bv4l2_fh_(?:add|del)\(\s*[^,()]+\)", text) and "k618_v4l2_fh_add" not in text:
		text = re.sub(r"\bv4l2_fh_(add|del)\(\s*([^,()]+)\)", r"k618_v4l2_fh_\1(\2)", text)
		marker = re.search(r"k618_v4l2_fh_(?:add|del)\(", text).group(0)
		text = insert_top_level(text, marker,
			"/* 6.18: v4l2_fh_add/_del take a file to set its private_data (vendor_fix618.py) */\n"
			"static inline void k618_v4l2_fh_add(struct v4l2_fh *fh)\n{\n"
			"\tstruct file f = {};\n\n\tv4l2_fh_add(fh, &f);\n}\n\n"
			"static inline void k618_v4l2_fh_del(struct v4l2_fh *fh)\n{\n"
			"\tstruct file f = {};\n\n\tv4l2_fh_del(fh, &f);\n}\n")
		note(path, "v4l2_fh_add/del")
	# 6.8 起 vb2_queue.num_buffers 私有化：改用 vb2_get_num_buffers()
	text2 = re.sub(r"([\w.\[\]>-]*\bvb2q)->num_buffers\b", r"vb2_get_num_buffers(\1)", text) if "num_buffers" in text else text
	if text2 != text:
		note(path, "vb2 num_buffers")
		text = text2
	# 6.18 移除 gpio_free_array()：循环逐个 gpio_free，与 OnePlus 15 相机驱动一致
	text2 = re.sub(r"\bgpio_free_array\(\s*([^,()]+?)\s*,\s*([^;()]+?)\s*\);",
		r"{ unsigned int k618_i; for (k618_i = 0; k618_i < (\2); k618_i++) gpio_free((\1)[k618_i].gpio); }",
		text)
	if text2 != text:
		note(path, "gpio_free_array")
		text = text2
	# 6.8 起 sched_stat_runtime tracepoint 移除 vruntime 参数：回调同步去掉该参数（与 OnePlus 15 game_opt 一致）
	# （同时覆盖一加通过 REGISTER_TRACE_VH(sched_stat_runtime, handler) 注册的 schedinfo）
	for name in set(re.findall(r"\bregister_trace_sched_stat_runtime\(\s*(\w+)", text)
			+ re.findall(r"\bREGISTER_TRACE_VH\(\s*sched_stat_runtime\s*,\s*(\w+)", text)):
		text2 = re.sub(r"(\b%s\s*\(\s*void\s*\*\s*\w+\s*,\s*struct\s+task_struct\s*\*\s*\w+\s*,\s*u64\s+\w+)"
			r"\s*,\s*u64\s+\w+\s*\)" % re.escape(name), r"\1)", text)
		if text2 != text:
			note(path, "sched_stat_runtime")
			text = text2
	# 缺少 <linux/plist.h> 的 plist_node_init()（6.6 曾间接包含；如 OnePlus 13 sched_assist sa_common.h）
	text, did = include_if(text, r"\bplist_(?:node_init|head_init|add|del)\s*\(", "linux/plist.h")
	if did:
		note(path, "include linux/plist.h")
	# 标为 __exit 的驱动 .remove：6.18 中 section mismatch 视为错误（如 fpga_monitor），modpost 会拒绝；
	# 改为常规函数
	for name in set(re.findall(r"\.remove\s*=\s*__exit_p\(\s*(\w+)\s*\)", text)):
		text2 = re.sub(r"\.remove\s*=\s*__exit_p\(\s*%s\s*\)" % name, ".remove = %s" % name, text)
		text2 = re.sub(r"(\b(?:static\s+)?(?:int|void)\s+)__exit\s+(%s\s*\()" % name, r"\1\2", text2)
		if text2 != text:
			note(path, "__exit remove")
			text = text2
	# 6.13+ device_find_child() 的 match 回调接收 const data（device_match_t）：如充电驱动 dev_is_pm8550b 等
	for name in set(re.findall(r"\bdevice_find_child\(\s*[^,()]+,\s*[^,()]+,\s*(\w+)\s*\)", text)):
		text2 = re.sub(r"(\bint\s+%s\s*\(\s*struct\s+device\s*\*\s*\w+\s*,\s*)void\s*\*" % re.escape(name),
			r"\1const void *", text)
		if text2 != text:
			note(path, "device_find_child match")
			text = text2
	# 6.16 移除 page->index（迁至 folio）：HybridSwap 在 bio 页的 index 中保存扇区号
	text2 = re.sub(r"((?:\b\w+\s*(?:->|\.)\s*)*\bdest_pages\[\s*\w+\s*\])->index\b", r"page_folio(\1)->index", text) if "dest_pages" in text else text
	if text2 != text:
		note(path, "page index")
		text = text2
	# 6.18 ACK 中 android_rvh_after_dequeue_task 额外传入 dequeue_task() 返回值：回调（如一加 sched_tune）补参忽略
	for name in set(re.findall(r"\bregister_trace_android_rvh_after_dequeue_task\(\s*(\w+)", text)):
		text2 = re.sub(r"(\b%s\s*\(\s*void\s*\*\s*\w+\s*,\s*struct\s+rq\s*\*\s*\w+\s*,\s*struct\s+task_struct"
			r"\s*\*\s*\w+\s*,\s*int\s+\w+)\s*\)" % re.escape(name), r"\1, bool *k618_dequeue_result)", text)
		if text2 != text:
			note(path, "after_dequeue_task")
			text = text2
	# 6.18 移除 hrtimer_clock_base.get_time：改用 hrtimer_cb_get_time() 获取定时器时钟
	text2 = text
	if "->get_time()" in text:
		text2 = re.sub(r"(&?)\b([\w.>-]+?)\.base->get_time\(\)", lambda m: "hrtimer_cb_get_time(&%s)" % m.group(2) if not m.group(1) else m.group(0), text2)
		text2 = re.sub(r"\b([\w>-]+?)->base->get_time\(\)", r"hrtimer_cb_get_time(\1)", text2)
	if text2 != text:
		note(path, "hrtimer get_time")
		text = text2
	# 6.8 起 eventfd_signal() 不再接收 count 参数（原固定为 1）
	text2 = text
	if "eventfd_signal" in text2:
		text2 = re.sub(r"\beventfd_signal\(\s*([^,()]+?)\s*,\s*1\s*\)", r"eventfd_signal(\1)", text2)
		# ……且返回值改为 void：原接收返回值的赋值改赋 1
		text2 = re.sub(r"\b(\w+)\s*=\s*eventfd_signal\(([^;]+?)\)\s*;", r"eventfd_signal(\2);\n\t\1 = 1;\t/* op13: void since 6.8 */", text2)
	# page_memcg() 已移除：改取对应 folio 的 memcg
	if "page_memcg" in text2:
		text2 = re.sub(r"\bpage_memcg\(\s*([\w>.-]+)\s*\)", r"folio_memcg(page_folio(\1))", text2)
	# 6.17+ struct memory_notify 移除 status_change_nid：改为取区间首页所属节点
	if "status_change_nid" in text2:
		text2 = re.sub(r"\b(\w+)->status_change_nid\b", r"pfn_to_nid(\1->start_pfn)", text2)
	if text2 != text:
		note(path, "eventfd/page_memcg/memory_notify")
		text = text2
	# 6.15 移除 page_mapcount()：改取对应 folio 的 mapcount
	text2 = re.sub(r"\bpage_mapcount\(\s*(\w+)\s*\)", r"folio_mapcount(page_folio(\1))", text)
	if text2 != text:
		note(path, "page_mapcount")
		text = text2
	# 6.12 起 uprobe_consumer 回调新增会话 cookie 参数（__u64 *data）
	text2 = re.sub(r"(\(\s*struct\s+uprobe_consumer\s*\*\s*\w+\s*,\s*(?:unsigned\s+long\s+\w+\s*,\s*)?"
		r"struct\s+pt_regs\s*\*\s*\w+)\s*\)(\s*\{)", r"\1, __u64 *data)\2", text)
	if text2 != text:
		note(path, "uprobe handlers")
		text = text2
	# 6.x 中 kernel/irq/internals.h 已自带 irq_is_nmi()：重命名文件自带副本；
	# 另 6.10 起 desc->kstat_irqs 改为 per-CPU struct irqstat（计数在 .cnt 字段）
	if re.search(r"^static\s+(?:inline\s+)?bool\s+irq_is_nmi\s*\(", text, re.M) and "internals.h" in text:
		text = re.sub(r"\birq_is_nmi\b", "k618_irq_is_nmi", text)
		note(path, "irq_is_nmi")
	text2 = re.sub(r"\*\s*per_cpu_ptr\(\s*([\w>.-]+?->kstat_irqs)\s*,\s*(\w+)\s*\)", r"per_cpu_ptr(\1, \2)->cnt", text)
	if text2 != text:
		note(path, "kstat_irqs")
		text = text2
	# 6.18 不再导出 nr_irqs：在未自行定义 nr_irqs 的文件中改用 irq_get_nr_irqs()
	if re.search(r"\bnr_irqs\b", text) and not re.search(r"\b(?:int|unsigned|u32|u16|size_t)\s+(?:int\s+)?nr_irqs\b|->nr_irqs|\.nr_irqs", text):
		text2 = re.sub(r"\bnr_irqs\b(?!\s*\()", "irq_get_nr_irqs()", text)
		if text2 != text:
			note(path, "nr_irqs")
			text = text2
	# 6.7 起 kernel/sched/sched.h 已自带 css_tg()：包含该头文件的文件去掉自有副本
	if "kernel/sched/sched.h" in text:
		for fn in SCHED_H_FUNCS:
			text2 = re.sub(r"^(?:static\s+)?(?:inline\s+)?[\w \t\*]*?\b%s\s*\([^)]*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}\n" % fn,
				"/* %s(): kernel/sched/sched.h has it in 6.18 (vendor_fix618.py) */\n" % fn, text, flags=re.M)
			if text2 != text:
				note(path, "sched.h " + fn)
				text = text2
	text = fix_assign_str(path, text)
	text = fix_hrtimer_expr(path, text)
	# 一加 boot 头文件（oplus_project.h、oplus_midplat.h 等）使用 u32/int32_t 却未包含 types.h
	if "/boot/include/" in path and path.endswith(".h") and "#include <linux/types.h>" not in text:
		m = re.search(r"^#define\s+\w+_H_*\s*$", text, re.M)
		if m:
			text = text[:m.end()] + "\n#include <linux/types.h>" + text[m.end():]
			note(path, "include linux/types.h")
	# 一加项目信息（get_eng_version、FACTORY、AGING 等）被引用但头文件仅在部分宏下包含
	# （如 Wi-Fi cnss2/debug.h 仅在 IPC_LOGGING 下包含）：改为无条件包含
	if re.search(r"\bget_eng_version\s*\(", text) and "soc/oplus/system/oplus_project.h" in text \
			and "/* k618: oplus_project.h */" not in text:
		m = re.search(r"^#include\s*[<\"].*$", text, re.M)
		if m:
			text = text[:m.end()] + "\n#include <soc/oplus/system/oplus_project.h> /* k618: oplus_project.h */" + text[m.end():]
			note(path, "oplus_project.h")
	text = fix_qcacld(path, text)
	if path.endswith(".c"):
		text = fix_callbacks(path, text)
		if re.search(r"\bdevm_gpio_request\s*\(", text) and "k618_devm_gpio_request" not in text:
			text = re.sub(r"\bdevm_gpio_request\s*\(", "k618_devm_gpio_request(", text)
			if "linux/gpio.h" not in text:
				text, _ = include_if(text, r".", "linux/gpio.h")
			# 必须插在未被 #if 包裹的 #include 之后（指纹 fp_platform.c 末尾的 #include 落在未编译的 #if/#else 分支内）
			text = insert_top_level(text, "k618_devm_gpio_request(", DEVM_GPIO)
			note(path, "devm_gpio_request")
		# 6.x 在 drivers/thermal 之外将 struct thermal_zone_device 不透明化：显式包含其定义
		if re.search(r"\bstruct\s+thermal_zone_device\b", text) and \
				re.search(r"\b\w*tz\w*->(type|temperature|last_temperature|devdata|ops|tzp|mode|id|device)\b", text) and \
				"thermal_core.h" not in text:
			text, did = include_if(text, r".", "drivers/thermal/thermal_core.h")
			if did:
				note(path, "thermal_core.h")
		# 6.x 移除 v4l2_ioctl_ops 的 vidioc_g_ctrl/vidioc_s_ctrl（已由控制框架接管）
		text2 = re.sub(r"^[ \t]*\.vidioc_(?:[gs]_ctrl|queryctrl)\s*=\s*\w+\s*,[ \t]*\n", "", text, flags=re.M)
		if text2 != text:
			note(path, "v4l2 g/s_ctrl")
			text = text2
		text = fix_platform_remove(text, path)
		# 将 snd_soc_unregister_component 宏作为函数指针使用时，替换为静态包装函数
		if re.search(r"\bsnd_soc_unregister_component\b(?!\s*\()", text):
			text = re.sub(r"\bsnd_soc_unregister_component\b(?!\s*\()", "k618_snd_soc_unregister_component", text)
			# 插在首次使用前且未被 #if 包裹的最后一条 #include 之后（部分文件在下方还有 include；
			# aw882xx 的最后一条位于为假的版本 #if 内）
			first = text.index("k618_snd_soc_unregister_component")
			at, depth = 0, 0
			for x in re.finditer(r"^[ \t]*#[ \t]*(if|ifdef|ifndef|endif|include)\b.*$", text, re.M):
				if x.start() >= first:
					break
				d = x.group(1)
				if d in ("if", "ifdef", "ifndef"):
					depth += 1
				elif d == "endif":
					depth = max(depth - 1, 0)
				elif depth == 0:
					at = x.end()
			text = (text[:at] + "\n/* 6.18: snd_soc_unregister_component() is a macro (vendor_fix618.py) */\n"
				"static void k618_snd_soc_unregister_component(struct device *dev)\n"
				"{\n\tsnd_soc_unregister_component_by_driver(dev, NULL);\n}\n" + text[at:])
			note(path, "snd_soc_unregister_component")
		for used, header in ((r"\bv(?:malloc|zalloc|free)\s*\(", "linux/vmalloc.h"),
				(r"\bstruct\s+platform_device_id\b", "linux/mod_devicetable.h"),
				(r"\bstruct\s+platform_(?:device|driver)\b", "linux/platform_device.h"),
				(r"\balarmtimer_restart\b|\bstruct\s+alarm\b", "linux/alarmtimer.h"),
				# （wakeup source 须包含 <linux/device.h>，由它引入 pm_wakeup.h；切勿单独包含
				# pm_wakeup.h，否则会破坏音频 gpr 及其后所有模块编译）
				(r"\bwakeup_source_(?:add|remove|create|register)\s*\(", "linux/device.h"),
				(r"\bdevm_gpio_request(?:_one)?\s*\(", "linux/gpio.h")):
			text, did = include_if(text, used, header)
			if did:
				note(path, "include " + header)
	if text != orig:
		open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text)


def _fix_worker(path):
	changed.clear()
	fix(path)
	return path, changed.get(path, set())


def main(argv):
	targets = []
	for top in argv[1:]:
		if os.path.isfile(top):
			targets.append(top)
			continue
		for dp, ds, fs in os.walk(top):
			ds[:] = [d for d in ds if d != ".git"]
			for f in fs:
				if f.endswith((".c", ".h")):
					targets.append(os.path.join(dp, f))
	jobs = max(1, int(os.environ.get("JOBS", os.cpu_count() or 1)))
	if jobs > 1 and len(targets) >= 64:
		with multiprocessing.Pool(jobs) as pool:
			for p, rs in pool.imap_unordered(_fix_worker, targets, chunksize=32):
				if rs:
					changed[p] = rs
	else:
		for p in targets:
			fix(p)
	rules = {}
	for p, rs in changed.items():
		for r in rs:
			rules[r] = rules.get(r, 0) + 1
	print("vendor_fix618: %d files changed (%s)" % (len(changed), ", ".join("%s %d" % kv for kv in sorted(rules.items()))))
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv))
