#!/usr/bin/env python3
"""tshark(pdml)로 NFSv4 pcap 의 OPEN/CLOSE 를 RPC 단위로 분석한다.

TCP 에서는 한 프레임에 RPC 가 여러 개 묶여 올 수 있어서 프레임이 아니라 프레임 안의
rpc/nfs 레이어 쌍마다 한 건으로 센다. 순서는 (프레임 번호, 프레임 안 순번)이다.
stateid 는 해시가 아니라 원본 other(12바이트) 값으로 비교한다.

낡은 CLOSE 분류 (CLOSE 의 seqid 와, 같은 other 의 OPEN 계열 응답 seqid 를 비교):
- 확정      : 이 CLOSE 를 보내기 전에, 클라이언트가 더 높은 seqid 의 응답을 이미 받았다.
              서버 응답과 무관하게 낡은 값이다.
- 후보      : 더 높은 seqid 의 응답이 CLOSE 호출보다 늦게 도착했다. 클라이언트 쪽 캡처로는 서버가
              어떤 순서로 처리했는지 단정할 수 없다.
- 판정 불가 : 서버가 OLD_STATEID 로 거절했지만, 이 캡처에서 더 높은 seqid 응답을 찾지 못했다.
서버 응답(OK/OLD_STATEID/...)은 분류와 별개로 집계한다.
안전성 게이트: (확정 + 후보) CLOSE 중 서버가 OK 로 응답한 건수. 표준을 지키는 서버면 0 이다.
"""
import argparse, collections, json, subprocess, sys, tempfile
import xml.etree.ElementTree as ET

OP_CLOSE, OP_OPEN, OP_OPEN_CONFIRM, OP_OPEN_DOWNGRADE = 4, 18, 20, 21
EVIDENCE_OPS = (OP_OPEN, OP_OPEN_CONFIRM, OP_OPEN_DOWNGRADE)  # 응답에 stateid(seqid)를 싣는 op
STATUS = {0: "NFS4_OK", 10023: "NFS4ERR_STALE_STATEID", 10024: "NFS4ERR_OLD_STATEID",
          10025: "NFS4ERR_BAD_STATEID", 10022: "NFS4ERR_EXPIRED", 10026: "NFS4ERR_BAD_SEQID"}
OPNAME = {53: "SEQUENCE", 22: "PUTFH", 18: "OPEN", 3: "ACCESS", 9: "GETATTR", 4: "CLOSE",
          10: "GETFH", 5: "COMMIT", 25: "READ", 38: "WRITE", 20: "OPEN_CONFIRM", 21: "OPEN_DOWNGRADE"}


def to_int(s):
    try:
        return int(s, 0)
    except (TypeError, ValueError):
        return None


def parse_rpcs(pcap):
    """pdml 을 스트리밍으로 읽어 RPC 단위 레코드 리스트를 만든다."""
    errf = tempfile.TemporaryFile()  # 파이프로 받으면 출력이 많을 때 tshark 가 막힐 수 있다
    p = subprocess.Popen(["tshark", "-r", pcap, "-Y", "nfs", "-T", "pdml"],
                         stdout=subprocess.PIPE, stderr=errf)
    recs, frames, rpc_frames, parse_error = [], 0, 0, None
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
                elif n == "nfs.stateid.other":
                    others.append((f.get("show") or "").replace(":", "").lower())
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


def analyze(pcap):
    recs, frames, rpc_frames = parse_rpcs(pcap)
    calls = {r["xid"]: r for r in recs if r["call"]}
    replies = {r["xid"]: r for r in recs if not r["call"]}

    # 같은 other 의 "더 높은 seqid 를 알려 준" 응답(증거)을 모은다.
    evidence = collections.defaultdict(list)  # other -> [(위치, seqid)]
    for xid, r in replies.items():
        c = calls.get(xid)
        if c and any(o in EVIDENCE_OPS for o in c["ops"]) and r["seq"] is not None and r["other"]:
            if (r["stat"][0] if r["stat"] else None) == 0:
                evidence[r["other"]].append(((r["frame"], r["idx"]), r["seq"]))

    close_status = collections.Counter()
    open_status = collections.Counter()
    cls = {k: {"n": 0, "resp": collections.Counter()} for k in ("확정", "후보", "판정 불가")}
    examples = {}
    n_open = n_close = 0
    for xid, c in calls.items():
        k = kind(c)
        rp = replies.get(xid)
        if k == "OPEN":
            n_open += 1
            open_status[status_name(rp)] += 1
        elif k == "CLOSE":
            n_close += 1
            sn = status_name(rp)
            close_status[sn] += 1
            if c["seq"] is None or not c["other"]:
                continue
            pos = (c["frame"], c["idx"])
            higher = [p for p, s in evidence.get(c["other"], []) if s > c["seq"]]
            if any(p < pos for p in higher):
                label = "확정"
            elif higher:
                label = "후보"
            elif sn == "NFS4ERR_OLD_STATEID":
                label = "판정 불가"
            else:
                continue
            cls[label]["n"] += 1
            cls[label]["resp"][sn] += 1
            examples.setdefault(label, (c["frame"], c["other"], c["seq"]))

    stale_total = cls["확정"]["n"] + cls["후보"]["n"]
    stale_ok = cls["확정"]["resp"].get("NFS4_OK", 0) + cls["후보"]["resp"].get("NFS4_OK", 0)
    return {
        "frames": frames, "rpc_messages": len(recs), "coalesced_frames": rpc_frames,
        "calls": len(calls), "replies": len(replies),
        "open_calls": n_open, "close_calls": n_close,
        "open_status": dict(open_status), "close_status": dict(close_status),
        "stale": {k: {"n": v["n"], "resp": dict(v["resp"])} for k, v in cls.items()},
        "stale_total": stale_total,
        "stale_rate": round(stale_total / n_close, 4) if n_close else None,
        "stale_ok": stale_ok,  # 안전성 게이트: 0 이어야 정상
        "old_stateid": close_status.get("NFS4ERR_OLD_STATEID", 0),
        "bad_stateid": close_status.get("NFS4ERR_BAD_STATEID", 0),
        "stateids": len(evidence),
        "examples": {k: list(v) for k, v in examples.items()},
    }, recs


def flow_table(recs, target):
    target = target.lower().replace("0x", "")
    xids = {r["xid"] for r in recs if r["other"] and r["other"].startswith(target)}
    if not xids:
        print(f"stateid {target} 를 찾지 못했습니다")
        return
    print(f"\n== stateid {target} 의 호출/응답 흐름 (RPC 단위)")
    print("frame|idx|time(s)|방향|xid|ops|stateid_seqid|status")
    for r in sorted((r for r in recs if r["xid"] in xids), key=lambda r: (r["frame"], r["idx"])):
        ops = ",".join(OPNAME.get(o, str(o)) for o in r["ops"])
        st = "" if r["call"] else ",".join(str(s) for s in r["stat"])
        print(f"{r['frame']}|{r['idx']}|{r['t']:.6f}|{'C->S 호출' if r['call'] else 'S->C 응답'}|{r['xid']}|{ops}|{r['seq'] if r['seq'] is not None else ''}|{st}")


def report(a):
    print(f"NFS 프레임 {a['frames']}개, RPC 메시지 {a['rpc_messages']}개 (RPC 가 2개 이상 묶인 프레임 {a['coalesced_frames']}개)")
    print(f"RPC 호출: OPEN 포함 {a['open_calls']}, CLOSE 포함 {a['close_calls']} (전체 NFS 호출 {a['calls']}, 응답 {a['replies']})")
    print(f"OPEN 응답 상태: {a['open_status']}")
    print(f"CLOSE 응답 상태: {a['close_status']}")
    print(f"낡은 CLOSE: 확정 {a['stale']['확정']['n']}, 후보 {a['stale']['후보']['n']}, 판정 불가 {a['stale']['판정 불가']['n']}"
          f"  (확정+후보 {a['stale_total']}건 = CLOSE 의 {100 * (a['stale_rate'] or 0):.1f}%)")
    for k in ("확정", "후보", "판정 불가"):
        if a["stale"][k]["n"]:
            print(f"  {k} 의 서버 응답: {a['stale'][k]['resp']}   예) frame/other/seqid={a['examples'].get(k)}")
    gate = "통과" if a["stale_ok"] == 0 else "실패"
    print(f"안전성 게이트(낡은 CLOSE 에 OK 응답): {a['stale_ok']}건 -> {gate}")
    print(f"참고: OLD_STATEID {a['old_stateid']}건(표준 서버의 정상 보호 동작), BAD_STATEID {a['bad_stateid']}건, stateid {a['stateids']}개")
    print("주의: 분류는 클라이언트 쪽 캡처의 프레임 순서 기준이다. '후보'는 서버 처리 순서를 단정하지 못한다.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pcap")
    ap.add_argument("--stateid", help="흐름을 표로 볼 stateid other(원본 hex 또는 앞부분)")
    ap.add_argument("--json", help="분석 결과를 JSON 으로 저장")
    ap.add_argument("--measure", help="측정기 JSON 경로. --record 와 함께 쓰면 한 파일로 합친다")
    ap.add_argument("--record", help="측정 + 분석을 합친 실행 기록(run-*.json) 저장 경로")
    a = ap.parse_args()
    result, recs = analyze(a.pcap)
    report(result)
    if a.stateid:
        flow_table(recs, a.stateid)
    if a.json:
        json.dump(result, open(a.json, "w"), ensure_ascii=False, indent=2)
    if a.record:
        m = json.load(open(a.measure)) if a.measure else {}
        json.dump({"label": (m.get("params") or {}).get("label"), "pcap": a.pcap,
                   "measure": m, "analysis": result}, open(a.record, "w"), ensure_ascii=False, indent=2)
