#!/usr/bin/env python3
"""Compare strict BBRv3 against 0002's actual C algorithm on synthetic ACKs.

Uses the prepared strict tree. No target, root privileges, or network needed.
The simulated socket tests model transitions, not real scheduling or throughput.
"""
from pathlib import Path
import re
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "src/common"
TCP = COMMON / "net/ipv4"
PATCH = ROOT / "perf/patches/0002-bbr3.patch"

STUBS = r"""
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;
typedef uint64_t u64;
#define __bpf_kfunc
#define min(a,b) ((a)<(b)?(a):(b))
#define max(a,b) ((a)>(b)?(a):(b))
#define min_t(t,a,b) min((t)(a),(t)(b))
#define max_t(t,a,b) max((t)(a),(t)(b))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,y) ((x)=(y))
#define cmpxchg(p,o,n) do { if (*(p)==(o)) *(p)=(n); } while(0)
#define unlikely(x) (x)
#define WARN_ONCE(x,...) ({ bool v = !!(x); assert(!v); v; })
#define WARN_ON_ONCE(x) WARN_ONCE(x)
#define BUILD_BUG_ON(x) _Static_assert(!(x), #x)
#define BITS_PER_TYPE(t) (sizeof(t)*8)
#define DIV_ROUND_UP_ULL(a,b) (((a)+(b)-1)/(b))
#define div_u64(a,b) ((a)/(b))
#define do_div(a,b) ((a)/=(b))
#define ilog2(a) (63 - __builtin_clzll(a))
#define get_random_u32_below(n) ((n)/2)
#define before(a,b) ((s32)((u32)(a)-(u32)(b)) < 0)
#define after(a,b) before(b,a)
#define HZ 1000
#define msecs_to_jiffies(x) (x)
#define NSEC_PER_USEC 1000
#define USEC_PER_MSEC 1000
#define USEC_PER_SEC 1000000
#define MSEC_PER_SEC 1000
#define MAX_TCP_HEADER 256
#define GSO_LEGACY_MAX_SIZE 65536
#define TCP_INFINITE_SSTHRESH 0x7fffffff
#define TCP_PLB_SCALE 8
#define TCP_ECN_LOW 32
#define TCP_ECN_ECT_PERMANENT 64
enum tcp_ca_event { CA_EVENT_TX_START, CA_EVENT_ECN_IS_CE,
                    CA_EVENT_ECN_NO_CE, CA_EVENT_TLP_RECOVERY };
enum { TCP_CA_Open, TCP_CA_Recovery=3, TCP_CA_Loss };
enum { SK_PACING_NONE, SK_PACING_NEEDED };
struct tcp_plb_state { u8 rounds; u32 pause_until; };
struct net { struct { u32 sysctl_tcp_min_tso_segs, sysctl_tcp_plb_enabled; } ipv4; };
struct tcp_sock {
    u64 __kabi_reserved1, tcp_mstamp, delivered_mstamp, tcp_clock_cache, tcp_wstamp_ns;
    u32 mss_cache, snd_cwnd, snd_cwnd_clamp, prior_cwnd, delivered, delivered_ce,
        app_limited, srtt_us, snd_ssthresh, rcv_nxt, packets_out, lost, lost_out,
        is_cwnd_limited, is_sack_reneg, ecn_flags, fast_ack_mode, tlp_orig_data_app_limited;
};
struct sock {
    struct tcp_sock tp;
    u64 __kabi_reserved1, __kabi_reserved2, __kabi_reserved3,
        __kabi_reserved4, __kabi_reserved5, sk_pacing_rate, sk_max_pacing_rate;
    u32 sk_pacing_shift, sk_pacing_status, sk_gso_max_size, icsk_ca_state;
    struct tcp_congestion_ops *icsk_ca_ops;
    u64 priv[STRICT ? 13 : 19], guard;
};
struct rate_sample {
    long interval_us, rtt_us;
    u32 prior_delivered, acked_sacked, prior_in_flight, losses;
    s32 delivered, delivered_ce;
    bool is_ack_delayed, is_app_limited;
#if !STRICT
    bool is_ece, is_acking_tlp_retrans_seq;
    s32 lost;
    u32 tx_in_flight;
#endif
};
struct tcp_skb_cb { struct { u64 delivered_mstamp; u32 in_flight, lost, is_app_limited; } tx; };
struct sk_buff { struct tcp_skb_cb cb; u64 __kabi_reserved2; u32 count; };
static struct net test_net = { .ipv4.sysctl_tcp_min_tso_segs = 2 };
static u32 tcp_jiffies32;
#define tcp_sk(s) (&(s)->tp)
#define inet_csk(s) (s)
#define inet_csk_ca(s) ((void *)(s)->priv)
#define sock_net(s) (&test_net)
#define tcp_packets_in_flight(t) ((t)->packets_out)
#define tcp_snd_cwnd(t) ((t)->snd_cwnd)
#define tcp_snd_cwnd_set(t,n) ((t)->snd_cwnd=(n))
#define tcp_min_rtt(t) ((t)->srtt_us >> 3)
#define tcp_stamp_us_delta(a,b) ((u32)((a)-(b)))
#define tcp_skb_pcount(s) ((s)->count)
#define TCP_SKB_CB(s) ((struct tcp_skb_cb *)&(s)->cb)
#define IS_BUILTIN(x) 1
#define tcp_ecn_mode_any(t) 0
#define tcp_skb_tx_in_flight_is_suspicious(a,b,c) 0
#define tcp_plb_update_state(...)
#define tcp_plb_update_state_upon_rto(...)
#define tcp_plb_check_rehash(...)
#define dctcp_ece_ack_update(...)
"""

DRIVER = r"""
int main(void)
{
    struct sock socket = { .guard = 0x12345678, .sk_pacing_shift = 10,
        .sk_max_pacing_rate = UINT64_MAX, .sk_gso_max_size = 65536 };
    struct sock *sk = &socket;
    struct tcp_sock *tp = tcp_sk(sk);
    struct bbr *b = inet_csk_ca(sk);
    struct sk_buff skb = { .count = 1 };
    u32 modes = 0, phases = 0;

    assert(sizeof(*b) <= sizeof(sk->priv));
    tp->mss_cache = 1448;
    tp->snd_cwnd = 10;
    tp->snd_cwnd_clamp = 100000;
    tp->srtt_us = 160000;
    tp->is_cwnd_limited = 1;
    tp->delivered = UINT32_MAX - 100;
    tp->lost = UINT32_MAX - 2;
    bbr_init(sk);
#if STRICT
    struct sk_buff tail = { .count = 3 };
    tp->packets_out = 10;
    skb.count = 5;
    bbr3_snapshot(tp, &skb);
    skb.count = 2;
    bbr3_split(&skb, &tail, 5);
    assert(bbr3_tx(&skb)->in_flight == 12 && bbr3_tx(&tail)->in_flight == 15);
    assert(bbr3_tx(&tail)->lost == tp->lost);
    bbr3_shift(&skb, &tail, 2);
    assert(bbr3_tx(&skb)->in_flight == 14 && bbr3_tx(&tail)->in_flight == 13);
    bbr3_tx(&skb)->in_flight = 0;
    bbr3_split(&skb, &tail, 5);
    assert(bbr3_tx(&skb)->in_flight == 2 && bbr3_tx(&tail)->in_flight == 5);
    bbr3_ack(tp)->tlp_orig_data_app_limited = 1;
    bbr3_ack_begin(tp);
    assert(bbr3_ack(tp)->tlp_orig_data_app_limited);
    skb.count = 1;
#endif
    for (int i = 1; i <= 4096; ++i) {
        bool loss = i % 37 == 0;
        u32 n = 5 + (i/70)%20;
        struct rate_sample rs = { .delivered = n, .acked_sacked = n,
            .prior_delivered = tp->delivered, .interval_us = 20000,
            .rtt_us = 20000 + i%1000, .losses = loss,
            .is_app_limited = (i % 43 < 5) };
        tp->packets_out = i%17 ? tp->snd_cwnd : 1;
        rs.prior_in_flight = tp->packets_out;
        tp->delivered += n;
        tp->tcp_mstamp += 20000;
        tp->delivered_mstamp = tp->tcp_mstamp;
        tp->tcp_clock_cache = tp->tcp_wstamp_ns = tp->tcp_mstamp * 1000;
        tcp_jiffies32 += 20;
        skb.cb.tx.delivered_mstamp = tp->tcp_mstamp;
#if STRICT
        bbr3_snapshot(tp, &skb);
        bbr3_ack_begin(tp);
        bbr3_ack(tp)->prior_lost = bbr3_tx(&skb)->lost;
        bbr3_ack(tp)->tx_in_flight = bbr3_tx(&skb)->in_flight;
        bbr3_ack(tp)->is_acking_tlp_retrans_seq = i%97 == 0;
        bbr3_ack(tp)->tlp_orig_data_app_limited = rs.is_app_limited;
#else
        skb.cb.tx.lost = tp->lost;
        rs.tx_in_flight = skb.cb.tx.in_flight = tp->packets_out + 1;
        rs.lost = loss;
        rs.is_acking_tlp_retrans_seq = i%97 == 0;
        tp->tlp_orig_data_app_limited = rs.is_app_limited;
#endif
        if (loss) {
            bbr_ssthresh(sk);
            tp->lost++;
            bbr_skb_marked_lost(sk, &skb);
        }
        if (i%97 == 1) bbr_run_loss_probe_recovery(sk);
        if (i%111 == 0) bbr_undo_cwnd(sk);
        u32 state = i%233 == 0 ? TCP_CA_Loss : loss ? TCP_CA_Recovery : TCP_CA_Open;
        bbr_set_state(sk, state);
        sk->icsk_ca_state = state;
        bbr_main(sk, i, 0, &rs);
        assert(sk->guard == 0x12345678 && tp->snd_cwnd > 0);
        modes |= 1U << b->mode;
        if (b->mode == BBR_PROBE_BW) phases |= 1U << b->cycle_idx;
        printf("%u %u %u %llu %u %u %u %u %u %u\n", b->mode, b->cycle_idx,
            tp->snd_cwnd, (unsigned long long)sk->sk_pacing_rate,
            b->inflight_lo, b->inflight_hi, b->bw_lo, bbr_max_bw(sk),
            bbr_tso_segs(sk, tp->mss_cache), b->min_rtt_us);
    }
    assert(modes == 15 && phases == 15);
}
"""


def simulate(tmp, strict, source):
    # Compile the model up to the diagnostic accessor, then the RTO handler.
    model = source[source.index("#define BBR_VERSION"):]
    end = "static size_t bbr3_get_info" if strict else "static enum tcp_bbr_phase"
    state = "static void bbr3_set_state" if strict else "__bpf_kfunc static void bbr_set_state"
    model = model[:model.index(end)] + model[model.index(state):].split("\n}", 1)[0] + "\n}\n"
    extra, driver = "", DRIVER
    if strict:
        extra = (TCP / "tcp_bbr3.h").read_text().replace("#include <net/tcp.h>", "")
        driver = re.sub(r"\bbbr_", "bbr3_", driver).replace("struct bbr ", "struct bbr3 ")
    exe = tmp / ("strict" if strict else "original")
    subprocess.run(["cc", "-std=gnu11", "-O2", "-fno-strict-aliasing", f"-DSTRICT={int(strict)}",
                    "-x", "c", "-", "-o", exe], input=STUBS + extra + model + driver,
                   check=True, text=True)
    return subprocess.check_output([exe]).splitlines()


def check_image():
    """Check the registered names and function pointers in the ARM64 Image."""
    out = ROOT / "out/gki"
    config = (out / ".config").read_text().splitlines()
    assert 'CONFIG_DEFAULT_TCP_CONG="bbr"' in config
    assert 'CONFIG_DEFAULT_NET_SCH="fq"' in config
    assert b"tcp_bbr3.version=3" in (out / "modules.builtin.modinfo").read_bytes().split(b"\0")
    symbols = {}
    for row in (out / "System.map").read_text().splitlines():
        addr, _, name = row.split()[:3]
        if name == "_text" or name.startswith(("bbr", "tcp_bbr")):
            symbols[name] = int(addr, 16)
    image = (out / "arch/arm64/boot/Image").read_bytes()
    # ACK kg6 ARM64 tcp_congestion_ops offsets in bytes (pahole).
    for prefix, name in (("bbr3", b"bbr"), ("bbr", b"bbr1")):
        start = symbols[f"tcp_{prefix}_cong_ops"] - symbols["_text"]
        assert image[start+88:start+104].split(b"\0")[0] == name
        for offset, func in ((56, "main"), (136, "init")):
            target, = struct.unpack_from("<Q", image, start + offset)
            assert target == symbols[f"{prefix}_{func}"]
    print("PASS: Image bbr -> BBRv3, bbr1 -> ACK BBRv1, default bbr + fq")


def main():
    check_image()
    # ANDROID_KABI_USE also leaves a __kabi_reservedN union member behind.
    # Check the original reserve declarations before accepting an ACK update.
    for header, tag, slots in (("net/sock.h", "sock", range(1, 6)),
                               ("linux/tcp.h", "tcp_sock", (1,)),
                               ("linux/skbuff.h", "sk_buff", (2,))):
        text = (COMMON / "include" / header).read_text()
        body = text.split("struct " + tag + " {", 1)[1].split("\n};", 1)[0]
        for slot in slots:
            assert f"ANDROID_KABI_RESERVE({slot});" in body, (tag, slot)
            assert f"__kabi_reserved{slot}" not in text, (tag, slot)
    # Guard against leaking BBRv3's skb->__kabi_reserved2 snapshot into vendor
    # Wi-Fi WMM classifiers (qca_cld3_peach_v2 checks TX_STREAM_ACCELERATE_FLAG).
    assert "bbr3_tx_clear(skb);" in (TCP / "tcp_output.c").read_text()
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        src = "net/ipv4/tcp_bbr.c"
        path = tmp / src
        path.parent.mkdir(parents=True)
        path.write_bytes(subprocess.check_output(["git", "-C", COMMON, "show", "HEAD:" + src]))
        subprocess.run(["git", "apply", "--include=" + src, PATCH], cwd=tmp, check=True)
        ref = simulate(tmp, False, path.read_text())
        actual = simulate(tmp, True, (TCP / "tcp_bbr3.c").read_text())
        assert len(ref) == len(actual) == 4096
        for i, (a, b) in enumerate(zip(ref, actual), 1):
            assert a == b, f"ACK {i}: upstream {a!r}, strict {b!r}"
    print("PASS: 4096 ACKs, 4 modes, 4 ProbeBW phases, loss/TLP/RTO, wrap, split/shift")


if __name__ == "__main__":
    main()
