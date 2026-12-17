#!/usr/bin/env python3
"""tshark(pdml)로 NFSv4 pcap 의 OPEN/CLOSE 를 RPC 단위로 분석한다.

TCP 에서는 한 프레임에 RPC 가 여러 개 묶여 올 수 있어서, 프레임이 아니라 프레임 안의
rpc/nfs 레이어 쌍마다 한 건으로 센다. 순서는 (프레임 번호, 프레임 안 순번)으로 유지한다.

출력:
- OPEN/CLOSE 호출 수, 응답 상태 코드 집계(응답 없는 호출은 "응답 없음"으로 따로 집계)
- stateid(other 해시) 별 seqid 흐름
- "낡은 CLOSE 후보": 같은 stateid 에 대해 서버가 이미 더 높은 seqid 로 응답한 것을 본 뒤에
  그보다 낮은 seqid 로 보낸 CLOSE, 그리고 그 CLOSE 에 대한 서버 응답
--stateid 0x... 를 주면 해당 stateid 와 관련된 RPC 의 호출/응답 흐름을 표로 출력한다.
"""
import argparse, collections, subprocess, sys, tempfile
import xml.etree.ElementTree as ET

OP_CLOSE, OP_OPEN = 4, 18
STATUS = {0: "NFS4_OK", 10023: "NFS4ERR_STALE_STATEID", 10024: "NFS4ERR_OLD_STATEID",
          10025: "NFS4ERR_BAD_STATEID", 10022: "NFS4ERR_EXPIRED", 10026: "NFS4ERR_BAD_SEQID"}
OPNAME = {53: "SEQUENCE", 22: "PUTFH", 18: "OPEN", 3: "ACCESS", 9: "GETATTR", 4: "CLOSE",
          10: "GETFH", 5: "COMMIT", 25: "READ", 38: "WRITE"}


def to_int(s):
    try:
        return int(s, 0)
    except (TypeError, ValueError):
        return None


def parse_rpcs(pcap):
    """pdml 을 스트리밍으로 읽어 RPC 단위 레코드 리스트를 만든다."""
    # stderr 는 임시 파일로 받는다(파이프로 받으면 출력이 많을 때 tshark 가 막힐 수 있다).
    errf = tempfile.TemporaryFile()
    p = subprocess.Popen(["tshark", "-r", pcap, "-Y", "nfs", "-T", "pdml"],
                         stdout=subprocess.PIPE, stderr=errf)
    recs, frames, rpc_frames = [], 0, 0
    parse_error = None
    try:
        frames, rpc_frames = _parse_stream(p.stdout, recs)
    except ET.ParseError as e:
        parse_error = e
    p.stdout.close()
    rc = p.wait()
    errf.seek(0)
    err = errf.read().decode(errors="replace").strip()
    errf.close()
    if rc != 0:
        # 파싱 예외보다 tshark 의 실제 실패 원인을 먼저 보여 준다.
        sys.exit(f"tshark 실패(종료 코드 {rc}): {err[:300] or '(stderr 없음)'}")
    if parse_error is not None:
        sys.exit(f"tshark 출력(XML)을 해석하지 못했습니다: {parse_error}" + (f"\n{err[:300]}" if err else ""))
    return recs, frames, rpc_frames


def _parse_stream(stream, recs):
    frames, rpc_frames = 0, 0
    for _, el in ET.iterparse(stream, events=("end",)):
        if el.tag != "packet":
            continue
        frames += 1
        num, t = None, 0.0
        for f in el.iter("field"):
            n = f.get("name")
            if n == "frame.number":
                num = int(f.get("show"))
            elif n == "frame.time_relative":
                t = float(f.get("show"))
        protos = el.findall("proto")
        idx = 0
        for i, pr in enumerate(protos):
            if pr.get("name") != "rpc":
                continue
            nfs = protos[i + 1] if i + 1 < len(protos) and protos[i + 1].get("name") == "nfs" else None
            xid = mtype = None
            for f in pr.iter("field"):
                if f.get("name") == "rpc.xid" and xid is None:
                    xid = f.get("show")
                elif f.get("name") == "rpc.msgtyp" and mtype is None:
                    mtype = f.get("show")
            if xid is None or mtype not in ("0", "1") or nfs is None:
                continue
            ops, seqs, others, stats = [], [], [], []
            for f in nfs.iter("field"):
                n = f.get("name")
                if n == "nfs.opcode":
                    ops.append(to_int(f.get("show")))
                elif n == "nfs.stateid.seqid":
                    seqs.append(to_int(f.get("show")))
                elif n == "nfs.stateid.other_hash":
                    others.append(f.get("show"))
                elif n == "nfs.nfsstat4":
                    stats.append(to_int(f.get("show")))
            recs.append({"frame": num, "idx": idx, "t": t, "xid": xid, "call": mtype == "0",
                         "ops": ops, "seq": seqs[0] if seqs else None,
                         "other": others[0] if others else None, "stat": stats})
            idx += 1
        if idx > 1:
            rpc_frames += 1
        el.clear()
    return frames, rpc_frames


def kind(r):
    return "OPEN" if OP_OPEN in r["ops"] else ("CLOSE" if OP_CLOSE in r["ops"] else None)


def status_name(r):
    if r is None:
        return "응답 없음"
    st = r["stat"][0] if r["stat"] else None
    return STATUS.get(st, f"status={st}")


def flow_table(recs, target):
    xids = {r["xid"] for r in recs if r["other"] == target}
    if not xids:
        print(f"stateid {target} 를 찾지 못했습니다")
        return
    print(f"\n== stateid {target} 의 호출/응답 흐름 (RPC 단위)")
    print("frame|idx|time(s)|방향|xid|ops|stateid_seqid|status")
    for r in sorted((r for r in recs if r["xid"] in xids), key=lambda r: (r["frame"], r["idx"])):
        ops = ",".join(OPNAME.get(o, str(o)) for o in r["ops"])
        st = "" if r["call"] else ",".join(str(s) for s in r["stat"])
        print(f"{r['frame']}|{r['idx']}|{r['t']:.6f}|{'C->S 호출' if r['call'] else 'S->C 응답'}|{r['xid']}|{ops}|{r['seq'] if r['seq'] is not None else ''}|{st}")


def main(pcap, stateid):
    recs, frames, rpc_frames = parse_rpcs(pcap)
    calls = {r["xid"]: r for r in recs if r["call"]}
    replies = {r["xid"]: r for r in recs if not r["call"]}
    print(f"NFS 프레임 {frames}개, RPC 메시지 {len(recs)}개 (RPC 가 2개 이상 묶인 프레임 {rpc_frames}개)")

    n_open = sum(1 for r in calls.values() if kind(r) == "OPEN")
    n_close = sum(1 for r in calls.values() if kind(r) == "CLOSE")
    print(f"RPC 호출: OPEN 포함 {n_open}, CLOSE 포함 {n_close} (전체 NFS 호출 {len(calls)}, 응답 {len(replies)})")

    for k in ("OPEN", "CLOSE"):
        cnt = collections.Counter(status_name(replies.get(x)) for x, r in calls.items() if kind(r) == k)
        total = sum(cnt.values())
        print(f"{k} 응답 상태 (합계 {total}): {dict(cnt)}")

    events = []
    for xid, r in calls.items():
        if kind(r) == "CLOSE" and r["seq"] is not None and r["other"]:
            events.append(((r["frame"], r["idx"]), "close_call", r["other"], r["seq"], xid))
    for xid, r in replies.items():
        c = calls.get(xid)
        if c and kind(c) == "OPEN" and r["seq"] is not None and r["other"]:
            events.append(((r["frame"], r["idx"]), "open_reply", r["other"], r["seq"], xid))
    events.sort()

    max_open, stale, seq_seen = {}, [], collections.defaultdict(set)
    for key, ev, other, seq, xid in events:
        seq_seen[other].add(seq)
        if ev == "open_reply":
            max_open[other] = max(max_open.get(other, 0), seq)
        elif seq < max_open.get(other, 0):
            stale.append((key[0], other, seq, max_open[other], xid))

    print(f"관찰된 stateid(other 해시) 수: {len(seq_seen)}")
    print(f"낡은 CLOSE 후보(서버가 더 높은 seqid 를 응답한 것을 본 뒤 낮은 seqid 로 보낸 CLOSE): {len(stale)}건")
    if stale:
        res = collections.Counter(status_name(replies.get(x)) for *_, x in stale)
        print(f"  그 CLOSE 에 대한 서버 응답: {dict(res)}")
        for fr, other, seq, mx, _ in stale[:3]:
            print(f"  예) frame {fr}: stateid {other} CLOSE seqid={seq} (이미 응답된 최대 seqid={mx})")
    print("주의: 후보는 캡처(클라이언트 쪽)에서 본 순서로 판정한 것이다. 클라이언트가 OPEN 응답을 받기 전에 보낸 CLOSE 는"
          " 후보에 잡히지 않으므로, 낡은 CLOSE 의 전체 수는 'CLOSE 응답 상태'의 OLD_STATEID 건수를 본다.")
    if stateid:
        flow_table(recs, stateid)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pcap")
    ap.add_argument("--stateid", help="흐름을 표로 볼 stateid other 해시, 예: 0x3086cc51")
    a = ap.parse_args()
    main(a.pcap, a.stateid)
