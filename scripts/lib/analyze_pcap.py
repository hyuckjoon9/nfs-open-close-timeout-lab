#!/usr/bin/env python3
"""tshark 로 NFSv4 pcap 의 OPEN/CLOSE 를 분석한다.

- OPEN/CLOSE 호출 수와 응답 상태 코드 집계
- stateid(other 해시) 별 seqid 흐름
- "낡은 CLOSE": 같은 stateid 에 대해 서버가 이미 더 높은 seqid 를 응답한 뒤 그보다 낮은 seqid 로 온 CLOSE,
  그리고 그 CLOSE 에 서버가 어떻게 응답했는지
"""
import collections, subprocess, sys

OP_CLOSE, OP_OPEN = 4, 18
STATUS = {0: "NFS4_OK", 10023: "NFS4ERR_STALE_STATEID", 10024: "NFS4ERR_OLD_STATEID",
          10025: "NFS4ERR_BAD_STATEID", 10026: "NFS4ERR_BAD_SEQID", 10022: "NFS4ERR_EXPIRED"}
FIELDS = ["frame.number", "frame.time_relative", "rpc.xid", "rpc.msgtyp",
          "nfs.opcode", "nfs.stateid.seqid", "nfs.stateid.other_hash", "nfs.nfsstat4"]


def run_tshark(pcap):
    cmd = ["tshark", "-r", pcap, "-Y", "nfs", "-T", "fields", "-E", "separator=/t",
           "-E", "occurrence=a", "-E", "aggregator=,"]
    for f in FIELDS:
        cmd += ["-e", f]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit(f"tshark 실패: {p.stderr.strip()[:300]}")
    return p.stdout.splitlines()


def ints(s):
    out = []
    for x in s.split(","):
        x = x.strip()
        if x:
            try: out.append(int(x, 0))
            except ValueError: pass
    return out


def main(pcap):
    calls, replies = {}, {}
    for line in run_tshark(pcap):
        c = line.split("\t")
        if len(c) < len(FIELDS):
            c += [""] * (len(FIELDS) - len(c))
        num, t, xid, mtype, ops, seqs, other, stat = c[:8]
        if not xid or mtype not in ("0", "1"):
            continue
        rec = {"n": int(num), "t": float(t or 0), "ops": ints(ops), "seq": ints(seqs),
               "other": other.split(",")[0].strip() if other else "", "stat": ints(stat)}
        (calls if mtype == "0" else replies)[xid] = rec

    kind = lambda r: "OPEN" if OP_OPEN in r["ops"] else ("CLOSE" if OP_CLOSE in r["ops"] else None)
    n_open = sum(1 for r in calls.values() if kind(r) == "OPEN")
    n_close = sum(1 for r in calls.values() if kind(r) == "CLOSE")
    print(f"RPC 호출: OPEN 포함 {n_open}, CLOSE 포함 {n_close} (전체 NFS 호출 {len(calls)})")

    stat_count = {"OPEN": collections.Counter(), "CLOSE": collections.Counter()}
    for xid, r in calls.items():
        k = kind(r)
        rp = replies.get(xid)
        if k and rp:
            # 복합(compound) 응답의 첫 상태값은 전체 상태다.
            st = rp["stat"][0] if rp["stat"] else None
            stat_count[k][STATUS.get(st, f"status={st}")] += 1
    for k in ("OPEN", "CLOSE"):
        print(f"{k} 응답 상태: {dict(stat_count[k]) or '없음'}")

    # stateid 별 seqid 흐름과 낡은 CLOSE 탐지 (프레임 순서)
    events = []
    for xid, r in calls.items():
        k = kind(r)
        if k == "CLOSE" and r["seq"] and r["other"]:
            events.append((r["n"], "close_call", r["other"], r["seq"][0], xid))
    for xid, r in replies.items():
        c = calls.get(xid)
        if c and kind(c) == "OPEN" and r["seq"] and r["other"]:
            events.append((r["n"], "open_reply", r["other"], r["seq"][0], xid))
    events.sort()

    max_open_seq = {}
    stale = []
    seq_seen = collections.defaultdict(set)
    for n, ev, other, seq, xid in events:
        seq_seen[other].add(seq)
        if ev == "open_reply":
            max_open_seq[other] = max(max_open_seq.get(other, 0), seq)
        elif seq < max_open_seq.get(other, 0):
            stale.append((n, other, seq, max_open_seq[other], xid))

    print(f"관찰된 stateid(other 해시) 수: {len(seq_seen)}")
    for other, seqs in list(seq_seen.items())[:5]:
        print(f"  stateid {other}: seqid {min(seqs)}..{max(seqs)} ({len(seqs)}종)")
    print(f"낡은 CLOSE 후보(서버가 더 높은 seqid 를 응답한 뒤 낮은 seqid 로 온 CLOSE): {len(stale)}건")
    res = collections.Counter()
    for n, other, seq, mx, xid in stale:
        rp = replies.get(xid)
        st = (rp["stat"][0] if rp and rp["stat"] else None)
        res[STATUS.get(st, f"status={st}" if rp else "응답 없음")] += 1
    if stale:
        print(f"  그 CLOSE 에 대한 서버 응답: {dict(res)}")
        for n, other, seq, mx, xid in stale[:3]:
            print(f"  예) frame {n}: stateid {other} CLOSE seqid={seq} (이미 응답된 최대 seqid={mx})")
    print("주의: 후보는 프레임 도착 순서로 판정한 것이며, 클라이언트가 실제로 낡은 값을 보냈는지는 Wireshark 로 프레임을 직접 확인해야 한다.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("사용: analyze_pcap.py <file.pcap>")
    main(sys.argv[1])
