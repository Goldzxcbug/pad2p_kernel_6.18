#!/usr/bin/env python3
"""
pad2p_afdo.py: Record PMUv3 kernel samples (cpu-cycles:k) from a rooted Android device
via simpleperf, symbolize against unstripped DWARF5 vmlinux via llvm-symbolizer, and
generate an LLVM extbinary AutoFDO profile matching perf/kernel.afdo.

Subcommands:
  record   --name <scene> [--duration 60] [--freq 4000] [--out-dir out/afdo] [--serial <adb>]
  convert  --vmlinux out/boot/full/vmlinux --output out/afdo/kernel-pad2p.afdo <ipcounts.tsv[:weight]...>
  merge    --output perf/kernel-pad2p.afdo <profile.afdo[:weight]...>
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys
import time


def run_cmd(cmd, input_text=None, check=True):
    p = subprocess.run(
        cmd,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if check and p.returncode != 0:
        sys.stderr.write(f"Command failed ({p.returncode}): {' '.join(cmd)}\n")
        if p.stderr:
            sys.stderr.write(p.stderr + "\n")
        sys.exit(p.returncode)
    return p


def adb_base(serial):
    return ["adb", "-s", serial] if serial else ["adb"]


def get_vmlinux_text_bounds(vmlinux):
    """Return (vmlinux_text_addr, [(start, end), ...]) for executable sections in vmlinux."""
    p = run_cmd(["readelf", "-sW", vmlinux])
    vmlinux_text = None
    for line in p.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[7] == "_text":
            vmlinux_text = int(parts[1], 16)
            break
    if vmlinux_text is None:
        sys.exit(f"Could not find _text symbol in {vmlinux}")

    ps = run_cmd(["readelf", "-SW", vmlinux])
    ranges = []
    for line in ps.stdout.splitlines():
        m = re.match(
            r"\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+([0-9a-fA-F]+)\s+[0-9a-fA-F]+\s+([0-9a-fA-F]+)\s+\S+\s+(\S+)",
            line,
        )
        if not m:
            continue
        name, addr_s, size_s, flags = m.groups()
        if "X" in flags:
            start = int(addr_s, 16)
            size = int(size_s, 16)
            if start and size:
                ranges.append((start, start + size))
    return vmlinux_text, ranges


def cmd_record(args):
    os.makedirs(args.out_dir, exist_ok=True)
    out_tsv = os.path.join(args.out_dir, f"{args.name}.ipcounts.tsv")
    remote_data = f"/data/local/tmp/pad2p_afdo_{args.name}.data"
    adb = adb_base(args.serial)

    # 1. Read live kernel _text (temporarily toggling kptr_restrict) and uname
    probe_sh = (
        "orig=$(cat /proc/sys/kernel/kptr_restrict)\n"
        "echo 0 > /proc/sys/kernel/kptr_restrict\n"
        "t=$(grep -m1 ' T _text$' /proc/kallsyms | cut -d' ' -f1)\n"
        "echo \"$orig\" > /proc/sys/kernel/kptr_restrict\n"
        "echo TEXT=0x$t\n"
        "echo UNAME=$(uname -r)\n"
        "echo SCX=$(cat /sys/kernel/sched_ext/state 2>/dev/null)\n"
    )
    info = run_cmd(adb + ["shell", "su", "-c", "sh"], input_text=probe_sh).stdout
    meta = {}
    for line in info.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            meta[k.strip()] = v.strip()

    live_text = int(meta.get("TEXT", "0x0"), 16)
    if live_text == 0:
        sys.exit(f"Failed to read live kernel _text address from /proc/kallsyms (got: {info!r})")

    print(
        f"[record] scene={args.name} duration={args.duration}s freq={args.freq}Hz "
        f"live_text=0x{live_text:x} uname={meta.get('UNAME')} scx={meta.get('SCX')}",
        flush=True,
    )

    # 2. Record on device
    rec_sh = (
        f"rm -f {remote_data}\n"
        f"simpleperf record -e cpu-cycles:k -a -f {args.freq} -m {args.mmap_pages} "
        f"--duration {args.duration} -o {remote_data} 2>&1\n"
    )
    t0 = time.time()
    rec_out = run_cmd(adb + ["shell", "su", "-c", "sh"], input_text=rec_sh).stdout
    elapsed = time.time() - t0

    recorded = 0
    lost = 0
    for line in rec_out.splitlines():
        m = re.search(r"Samples recorded:\s*([\d,]+)\.\s*Samples lost:\s*([\d,]+)", line)
        if m:
            recorded = int(m.group(1).replace(",", ""))
            lost = int(m.group(2).replace(",", ""))
        if "simpleperf" in line:
            print("  " + line.strip(), flush=True)

    # 3. Aggregate [kernel.kallsyms] vaddr_in_file counts natively on device
    agg_sh = (
        f'simpleperf report -i {remote_data} -n --sort dso,vaddr_in_file '
        f'--dsos "[kernel.kallsyms]" 2>/dev/null\n'
        f"rm -f {remote_data}\n"
    )
    agg_out = run_cmd(adb + ["shell", "su", "-c", "sh"], input_text=agg_sh).stdout

    ip_counts = []
    kernel_samples = 0
    for line in agg_out.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] == "[kernel.kallsyms]" and parts[3].startswith("0x"):
            try:
                cnt = int(parts[1])
                addr = int(parts[3], 16)
            except ValueError:
                continue
            ip_counts.append((addr, cnt))
            kernel_samples += cnt

    ip_counts.sort(key=lambda x: -x[1])
    with open(out_tsv, "w") as f:
        f.write(f"# scene={args.name}\n")
        f.write(f"# live_text=0x{live_text:x}\n")
        f.write(f"# uname={meta.get('UNAME', '')}\n")
        f.write(f"# scx={meta.get('SCX', '')}\n")
        f.write(f"# duration={args.duration}\n")
        f.write(f"# freq={args.freq}\n")
        f.write(f"# samples_recorded={recorded}\n")
        f.write(f"# samples_lost={lost}\n")
        f.write(f"# kernel_samples={kernel_samples}\n")
        f.write(f"# unique_kernel_ips={len(ip_counts)}\n")
        for addr, cnt in ip_counts:
            f.write(f"0x{addr:x}\t{cnt}\n")

    print(
        f"[record] wrote {out_tsv} ({elapsed:.1f}s): "
        f"kernel_samples={kernel_samples}/{recorded} (lost={lost}), unique_ips={len(ip_counts)}"
    )


class ProfileNode:
    __slots__ = ("total", "head", "body", "inlined")

    def __init__(self):
        self.total = 0
        self.head = 0
        # (rel_line, discriminator) -> count
        self.body = collections.defaultdict(int)
        # (rel_line, discriminator, callee_name) -> ProfileNode
        self.inlined = {}

    def get_callee(self, loc, name):
        key = (loc[0], loc[1], name)
        node = self.inlined.get(key)
        if node is None:
            node = ProfileNode()
            self.inlined[key] = node
        return node


def format_loc(rel_line, disc):
    return f"{rel_line}.{disc}" if disc else f"{rel_line}"


def emit_node(out, node, indent):
    prefix = " " * indent
    for (rel_line, disc), cnt in sorted(node.body.items()):
        out.write(f"{prefix}{format_loc(rel_line, disc)}: {cnt}\n")
    for (rel_line, disc, callee), child in sorted(node.inlined.items()):
        out.write(f"{prefix}{format_loc(rel_line, disc)}: {callee}:{child.total}\n")
        emit_node(out, child, indent + 1)


def sanitize_func_name(name):
    if not name or name == "??" or " " in name or "\t" in name:
        return None
    return name


def load_ipcounts_file(path, weight, vmlinux_text, text_ranges, merged_counts):
    live_text = None
    in_range = 0
    out_range = 0
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#"):
                m = re.match(r"#\s*live_text=(0x[0-9a-fA-F]+)", line)
                if m:
                    live_text = int(m.group(1), 16)
                continue
            if live_text is None:
                sys.exit(f"{path}: missing '# live_text=0x...' header")
            parts = line.split("\t")
            if len(parts) != 2:
                continue
            addr = int(parts[0], 16)
            cnt = int(round(int(parts[1]) * weight))
            if cnt <= 0:
                continue
            static_addr = addr - live_text + vmlinux_text
            if any(lo <= static_addr < hi for lo, hi in text_ranges):
                merged_counts[static_addr] += cnt
                in_range += cnt
            else:
                out_range += cnt
    return in_range, out_range


def symbolize_addresses(vmlinux, addrs):
    """Run llvm-symbolizer --inlining --no-demangle --output-style=JSON in batches."""
    results = {}
    batch_size = 8000
    for i in range(0, len(addrs), batch_size):
        batch = addrs[i : i + batch_size]
        stdin_text = "\n".join(f"0x{a:x}" for a in batch) + "\n"
        p = run_cmd(
            [
                "llvm-symbolizer",
                "--inlining",
                "--no-demangle",
                "--output-style=JSON",
                f"--obj={vmlinux}",
            ],
            input_text=stdin_text,
        )
        lines = p.stdout.splitlines()
        if len(lines) != len(batch):
            sys.exit(
                f"llvm-symbolizer returned {len(lines)} lines for {len(batch)} addresses"
            )
        for addr, line in zip(batch, lines):
            d = json.loads(line)
            results[addr] = d.get("Symbol", [])
    return results


def cmd_convert(args):
    vmlinux_text, text_ranges = get_vmlinux_text_bounds(args.vmlinux)
    merged = collections.defaultdict(int)
    total_in = 0
    total_out = 0

    for spec in args.inputs:
        if ":" in spec and not os.path.exists(spec):
            path, w_s = spec.rsplit(":", 1)
            weight = float(w_s)
        else:
            path, weight = spec, 1.0
        in_c, out_c = load_ipcounts_file(path, weight, vmlinux_text, text_ranges, merged)
        total_in += in_c
        total_out += out_c
        print(
            f"[convert] loaded {path} (weight={weight}): in_vmlinux={in_c}, out_of_range={out_c}"
        )

    if not merged:
        sys.exit("No valid vmlinux samples to convert")

    addrs = sorted(merged.keys())
    print(f"[convert] symbolizing {len(addrs)} unique kernel IPs against {args.vmlinux} ...")
    sym_map = symbolize_addresses(args.vmlinux, addrs)

    roots = {}
    mapped_samples = 0
    unmapped_samples = 0

    for addr in addrs:
        cnt = merged[addr]
        frames = sym_map.get(addr, [])
        # llvm-symbolizer returns innermost -> outermost; reverse to root -> leaf
        chain = []
        for fr in reversed(frames):
            fn = sanitize_func_name(fr.get("FunctionName", ""))
            line = fr.get("Line", 0)
            start_line = fr.get("StartLine", 0)
            disc = fr.get("Discriminator", 0)
            if not fn or line <= 0 or start_line <= 0:
                continue
            rel = line - start_line
            if rel < 0:
                rel = 0
            chain.append((fn, rel, disc))

        if not chain:
            unmapped_samples += cnt
            continue

        mapped_samples += cnt
        root_fn, root_rel, root_disc = chain[0]
        node = roots.get(root_fn)
        if node is None:
            node = ProfileNode()
            roots[root_fn] = node
        node.total += cnt
        if len(chain) == 1:
            node.body[(root_rel, root_disc)] += cnt
            if root_rel <= 1:
                node.head += cnt
        else:
            cur_loc = (root_rel, root_disc)
            for idx in range(1, len(chain)):
                fn, rel, disc = chain[idx]
                node = node.get_callee(cur_loc, fn)
                node.total += cnt
                if idx == len(chain) - 1:
                    node.body[(rel, disc)] += cnt
                else:
                    cur_loc = (rel, disc)

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    txt_path = args.text_output or (args.output + ".txt")
    with open(txt_path, "w") as out:
        for fn in sorted(roots.keys()):
            node = roots[fn]
            out.write(f"{fn}:{node.total}:{node.head}\n")
            emit_node(out, node, 1)

    run_cmd(
        [
            "llvm-profdata",
            "merge",
            "--sample",
            "--extbinary",
            "-o",
            args.output,
            txt_path,
        ]
    )

    if not args.keep_text:
        os.remove(txt_path)

    pct = 100.0 * mapped_samples / max(1, mapped_samples + unmapped_samples)
    top = sorted(roots.items(), key=lambda kv: -kv[1].total)[:10]
    print(
        f"[convert] wrote {args.output} ({os.path.getsize(args.output)} bytes): "
        f"functions={len(roots)}, mapped_samples={mapped_samples} ({pct:.1f}%), "
        f"unmapped={unmapped_samples}"
    )
    print("[convert] top 10 functions:")
    for fn, node in top:
        print(f"  {node.total:10d}  {fn}")


def cmd_merge(args):
    cmd = ["llvm-profdata", "merge", "--sample", "--extbinary", "-o", args.output]
    for spec in args.inputs:
        if ":" in spec and not os.path.exists(spec):
            path, w_s = spec.rsplit(":", 1)
            cmd.append(f"-weighted-input={w_s},{path}")
        else:
            cmd.append(spec)
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    run_cmd(cmd)
    print(f"[merge] wrote {args.output} ({os.path.getsize(args.output)} bytes)")


def main():
    ap = argparse.ArgumentParser(description="OPD2413 PMUv3 AutoFDO sampler & converter")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record", help="Record cpu-cycles:k samples from device via adb")
    p_rec.add_argument("--name", required=True, help="Scene name (e.g. desktop, game, container)")
    p_rec.add_argument("--duration", type=int, default=60, help="Recording duration in seconds")
    p_rec.add_argument("--freq", type=int, default=4000, help="Sampling frequency in Hz")
    p_rec.add_argument("--mmap-pages", type=int, default=1024, help="Kernel ring buffer pages per CPU")
    p_rec.add_argument("--out-dir", default="out/afdo", help="Output directory for ipcounts TSV")
    p_rec.add_argument("--serial", default=None, help="Optional adb serial")
    p_rec.set_defaults(func=cmd_record)

    p_conv = sub.add_parser("convert", help="Symbolize ipcounts TSV(s) to LLVM extbinary .afdo")
    p_conv.add_argument("--vmlinux", default="out/boot/full/vmlinux", help="Unstripped vmlinux")
    p_conv.add_argument("--output", required=True, help="Output .afdo path")
    p_conv.add_argument("--text-output", default=None, help="Optional intermediate text profile path")
    p_conv.add_argument("--keep-text", action="store_true", help="Keep intermediate text profile")
    p_conv.add_argument("inputs", nargs="+", help="One or more ipcounts.tsv[:weight]")
    p_conv.set_defaults(func=cmd_convert)

    p_mrg = sub.add_parser("merge", help="Merge multiple .afdo files with optional weights")
    p_mrg.add_argument("--output", required=True, help="Output merged .afdo path")
    p_mrg.add_argument("inputs", nargs="+", help="One or more file.afdo[:weight]")
    p_mrg.set_defaults(func=cmd_merge)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
