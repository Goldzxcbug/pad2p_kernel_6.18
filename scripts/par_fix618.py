#!/usr/bin/env python3
"""par_fix618.py <reference dir> <jobs> <dir>...：将参考仓的 k618_fix618.py 并行分发到 <jobs> 个
进程处理各目录。每个文件均按 k618_fix618.fix_file(path, rel) 处理（rel 相对于传入目录，遍历和跳过
规则与 k618_fix618.py <dir> 完全一致），产物完全等价，仅用于加速（build_vendor.sh 中单目录单轮
原本耗时约 3 分钟）。"""
import multiprocessing
import os
import sys

sys.path.insert(0, sys.argv[1])
import k618_fix618 as k  # noqa: E402


def files(top):
	top = top.rstrip("/")
	for dp, _dn, fns in os.walk(top):
		if "/.git" in dp or dp.endswith("/gen"):
			continue
		for fn in fns:
			p = os.path.join(dp, fn)
			if fn.endswith((".c", ".h")) and os.path.isfile(p) and not os.path.islink(p):
				yield p, os.path.relpath(p, top)


def one(job):
	p, rel = job
	return rel if k.fix_file(p, rel) else None


def main(argv):
	jobs = max(1, int(argv[2]))
	with multiprocessing.Pool(jobs) as pool:
		for top in argv[3:]:
			if not os.path.isdir(top):
				continue
			changed = [r for r in pool.map(one, list(files(top)), chunksize=16) if r]
			print(f"k618_fix618: {len(changed)} files changed ({top})")
			for c in changed[:40]:
				print("  ", c)
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv))
