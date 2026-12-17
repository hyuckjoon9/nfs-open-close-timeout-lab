#!/usr/bin/env python3
"""NFS 마운트 위에서 여러 스레드가 같은 파일을 open/close 하며 지연을 잰다.

한 프로세스의 여러 스레드 = 같은 pod 안의 여러 요청.
--lock striped 는 경로 해시로 고른 1,024개 락으로 같은 경로의 open()/close() 호출을
각각 직렬화한다(읽기와 보유 구간은 락 밖).
--lock-timeout-ms T 는 OPEN 쪽 락 대기에 제한을 둔다(0 이면 끝까지 기다림). 시간이 지나면 --on-timeout 에 따라
fail(이번 요청을 실패 처리), retry(최대 --lock-retries 번 다시 시도하다 실패 처리), unsafe(락 없이 진행 — 대조군).
CLOSE 는 어떤 경우에도 락을 끝까지 기다린다(CLOSE 를 건너뛰면 열린 핸들이 새기 때문).
--slow-open-ms D 는 특정 경로(--slow-path)의 open() 중 일부(--slow-open-prob)를 락을 잡은 채로 D ms 늘린다
(락 경합 비용만 보려는 인위적 지연이며 네트워크와 무관하다).
--mode reuse 는 같은 파일의 핸들을 참조 수로 공유하고, 참조가 0이 된 뒤 --reuse-idle-ms 동안 쓰이지 않으면
닫는다(앱 입장의 open/close 횟수는 그대로이고 실제 시스템 콜이 줄어든다). 이 모드는 --lock 을 쓰지 않으며,
핸들 표의 상태 변경(실제 open/close 포함)은 경로별 뮤텍스로 직렬화된다.
--procs N 은 전체 --threads 를 N개 프로세스에 나눠 배정한다. 락은 프로세스마다 독립이다
(같은 노드의 pod 여러 개를 흉내 낸다). 모든 프로세스는 같은 파일 집합을 쓴다.
"""
import argparse, bisect, json, multiprocessing, os, platform, random, re, sys, threading, time

RISK_WINDOW_NS = 5_000_000  # OPEN/CLOSE 시작 시각 차이 ±5ms 를 "위험 쌍"으로 본다


def pct(sorted_vals, p):
    if not sorted_vals:
        return None
    k = min(len(sorted_vals) - 1, int(round(p / 100 * (len(sorted_vals) - 1))))
    return sorted_vals[k]


def ms(ns):
    return None if ns is None else round(ns / 1e6, 3)


def op_counts(mnt):
    """/proc/self/mountstats 에서 해당 마운트의 OPEN/CLOSE 등 RPC 횟수를 읽는다."""
    try:
        txt = open("/proc/self/mountstats").read()
    except OSError:
        return {}
    for block in txt.split("\ndevice "):
        head = block.split("\n", 1)[0]
        if f" mounted on {mnt} " not in head + " ":
            continue
        out = {}
        for m in re.finditer(r"^\s*([A-Z_0-9]+):\s+(\d+)\s+(\d+)\s+(\d+)", block, re.M):
            if m.group(1) in ("OPEN", "OPEN_NOATTR", "OPEN_DOWNGRADE", "CLOSE"):
                out[m.group(1)] = int(m.group(2))
        return out
    return {}


def summarize(vals):
    s = sorted(vals)
    return {
        "count": len(s),
        "p50_ms": ms(pct(s, 50)), "p99_ms": ms(pct(s, 99)),
        "p999_ms": ms(pct(s, 99.9)), "max_ms": ms(s[-1] if s else None),
    }


class Entry:
    """--mode reuse 의 경로별 핸들 항목."""
    __slots__ = ("mu", "fd", "refs", "last", "opens", "closes")

    def __init__(self):
        self.mu, self.fd, self.refs, self.last, self.opens, self.closes = threading.Lock(), None, 0, 0, 0, 0


def worker_proc(a, paths, tid_base, nthreads, start_ns, stop_ns):
    """프로세스 하나가 nthreads 개의 스레드를 돌리고 이벤트를 모아 돌려준다. 락은 이 프로세스 안에서만 공유된다."""
    locks = [threading.Lock() for _ in range(a.stripes)] if a.lock == "striped" else None
    # 파이썬 hash() 는 프로세스마다 다르지만 한 프로세스 안에서는 일정하다.
    lock_of = [locks[hash(p) % a.stripes] for p in paths] if locks else [None] * len(paths)
    events = [[] for _ in range(nthreads)]  # (tid, path_idx, kind, t_call_ns, syscall_ns, wait_ns, slow)
    errors = [0] * nthreads
    cnt = [{"lock_timeouts": 0, "failed_requests": 0, "unlocked_opens": 0} for _ in range(nthreads)]
    table = [Entry() for _ in paths] if a.mode == "reuse" else None
    idle_ns = int(a.reuse_idle_ms * 1e6)
    done = threading.Event()

    def worker_reuse(k):
        tid = tid_base + k
        rng = random.Random(a.seed * 1000 + tid) if a.seed is not None else random.Random()
        ev = events[k]
        while time.perf_counter_ns() < start_ns:
            time.sleep(0.0005)
        while time.perf_counter_ns() < stop_ns:
            i = rng.randrange(len(paths))
            e = table[i]
            try:
                # --- 획득(필요하면 실제 open) ---
                t0 = time.perf_counter_ns()
                e.mu.acquire()
                t1 = time.perf_counter_ns()
                try:
                    if e.fd is None:
                        e.fd = os.open(paths[i], os.O_RDWR)
                        e.opens += 1
                    e.refs += 1
                    fd = e.fd
                finally:
                    t2 = time.perf_counter_ns()
                    e.mu.release()
                ev.append((tid, i, "open", t1, t2 - t1, t1 - t0, False))
                try:
                    os.pread(fd, 512, 0)
                    if a.hold_ms: time.sleep(rng.uniform(0, a.hold_ms) / 1000)
                finally:
                    # --- 반환(pread 가 실패해도 참조는 반드시 돌려준다. 실제 close 는 reaper 가 한다) ---
                    t0 = time.perf_counter_ns()
                    e.mu.acquire()
                    t1 = time.perf_counter_ns()
                    e.refs -= 1
                    if e.refs == 0:
                        e.last = t1
                    t2 = time.perf_counter_ns()
                    e.mu.release()
                    ev.append((tid, i, "close", t1, t2 - t1, t1 - t0, False))
            except OSError:
                errors[k] += 1
            if a.think_ms: time.sleep(rng.uniform(0, a.think_ms) / 1000)

    def reaper():
        while not done.is_set():
            now = time.perf_counter_ns()
            for e in table:
                if e.fd is not None and e.refs == 0 and now - e.last >= idle_ns and e.mu.acquire(blocking=False):
                    try:
                        if e.fd is not None and e.refs == 0 and time.perf_counter_ns() - e.last >= idle_ns:
                            fd, e.fd = e.fd, None   # 먼저 비워서 close 가 실패해도 중복 close 와 스레드 종료를 막는다
                            e.closes += 1
                            try:
                                os.close(fd)
                            except OSError:
                                errors[0] += 1
                    finally:
                        e.mu.release()
            time.sleep(0.0005)

    def worker(k):
        tid = tid_base + k
        rng = random.Random(a.seed * 1000 + tid) if a.seed is not None else random.Random()
        ev = events[k]
        while time.perf_counter_ns() < start_ns:
            time.sleep(0.0005)
        while time.perf_counter_ns() < stop_ns:
            i = rng.randrange(len(paths))
            p, lk = paths[i], lock_of[i]
            slow = a.slow_open_ms > 0 and i == a.slow_path and rng.random() < a.slow_open_prob
            try:
                # --- OPEN ---
                t0 = time.perf_counter_ns()
                held = True
                if lk and a.lock_timeout_ms > 0:
                    tries = 1 + (a.lock_retries if a.on_timeout == "retry" else 0)
                    held = False
                    for _ in range(tries):
                        if lk.acquire(timeout=a.lock_timeout_ms / 1000):
                            held = True
                            break
                        cnt[k]["lock_timeouts"] += 1
                    if not held:
                        if a.on_timeout == "unsafe":
                            cnt[k]["unlocked_opens"] += 1       # 대조군: 락 없이 진행
                        else:
                            cnt[k]["failed_requests"] += 1      # 이 요청은 하지 않는다
                            continue
                elif lk:
                    lk.acquire()
                t1 = time.perf_counter_ns()
                try:
                    fd = os.open(p, os.O_RDWR)
                    if slow: time.sleep(a.slow_open_ms / 1000)  # 락을 잡은 채로 인위적 지연
                finally:
                    t2 = time.perf_counter_ns()
                    if lk and held: lk.release()
                ev.append((tid, i, "open", t1, t2 - t1, t1 - t0, slow))
                os.pread(fd, 512, 0)
                if a.hold_ms: time.sleep(rng.uniform(0, a.hold_ms) / 1000)
                # --- CLOSE ---
                t0 = time.perf_counter_ns()
                if lk: lk.acquire()
                t1 = time.perf_counter_ns()
                try:
                    os.close(fd)
                finally:
                    t2 = time.perf_counter_ns()
                    if lk: lk.release()
                ev.append((tid, i, "close", t1, t2 - t1, t1 - t0, False))
            except OSError:
                errors[k] += 1
            if a.think_ms: time.sleep(rng.uniform(0, a.think_ms) / 1000)

    if a.mode == "reuse":
        ts = [threading.Thread(target=worker_reuse, args=(k,)) for k in range(nthreads)]
        rt = threading.Thread(target=reaper, daemon=True)
        rt.start()
    else:
        ts = [threading.Thread(target=worker, args=(k,)) for k in range(nthreads)]
    for t in ts: t.start()
    for t in ts: t.join()
    n_events = [e for evs in events for e in evs]
    if table is not None:
        done.set(); rt.join()
        for e in table:  # 남은 핸들 정리
            if e.fd is not None:
                fd, e.fd = e.fd, None
                e.closes += 1
                try:
                    os.close(fd)
                except OSError:
                    errors[0] += 1
        real = {"open": sum(e.opens for e in table), "close": sum(e.closes for e in table)}
    else:
        real = {"open": sum(1 for e in n_events if e[2] == "open"), "close": sum(1 for e in n_events if e[2] == "close")}
    return {"events": n_events, "errors": sum(errors), "real": real,
            "cnt": {k: sum(c[k] for c in cnt) for k in cnt[0]}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="/mnt/nfs/bench")
    ap.add_argument("--files", type=int, default=4, help="경합 대상 파일 수")
    ap.add_argument("--threads", type=int, default=8, help="전체 스레드 수(프로세스에 나눠 배정)")
    ap.add_argument("--procs", type=int, default=1, help="프로세스 수. 락은 프로세스마다 독립")
    ap.add_argument("--duration", type=float, default=30.0, help="초")
    ap.add_argument("--hold-ms", type=float, default=2.0, help="open 뒤 최대 보유 시간(무작위 0~N ms)")
    ap.add_argument("--think-ms", type=float, default=1.0, help="close 뒤 최대 대기(무작위 0~N ms)")
    ap.add_argument("--lock", choices=["none", "striped"], default="none")
    ap.add_argument("--stripes", type=int, default=1024)
    ap.add_argument("--lock-timeout-ms", type=float, default=0.0, help="OPEN 락 대기 제한(0=무제한). CLOSE 는 항상 무제한")
    ap.add_argument("--on-timeout", choices=["fail", "retry", "unsafe"], default="fail")
    ap.add_argument("--lock-retries", type=int, default=3, help="--on-timeout retry 일 때 추가 시도 횟수")
    ap.add_argument("--slow-open-ms", type=float, default=0.0, help="느린 open 의 추가 지연(락을 잡은 채로 sleep)")
    ap.add_argument("--slow-open-prob", type=float, default=0.02, help="--slow-path 의 open 중 느려지는 비율")
    ap.add_argument("--slow-path", type=int, default=0, help="느린 open 이 생기는 파일 번호")
    ap.add_argument("--mode", choices=["plain", "reuse"], default="plain",
                    help="plain: 매번 open/close, reuse: 핸들을 참조 수로 공유(--lock 무시)")
    ap.add_argument("--reuse-idle-ms", type=float, default=1000.0, help="reuse 모드에서 이 시간 동안 놀면 실제로 닫는다")
    ap.add_argument("--mount", default="/mnt/nfs", help="mountstats 조회용 마운트 지점")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--label", default=None, help="실험 이름. 결과 JSON 에 기록되어 요약 때 묶는 기준이 된다")
    ap.add_argument("--out", default=None, help="JSON 결과 경로")
    a = ap.parse_args()
    if a.procs < 1 or a.threads < a.procs:
        sys.exit("--procs 는 1 이상이고 --threads 보다 클 수 없습니다")

    os.makedirs(a.dir, exist_ok=True)
    paths = [os.path.join(a.dir, f"f{i:03d}.dat") for i in range(a.files)]
    for p in paths:
        if not os.path.exists(p):
            with open(p, "wb") as f:
                f.write(os.urandom(4096))

    # 전체 스레드를 프로세스에 고르게 나눈다. perf_counter_ns 는 시스템 전체 단조 시계라 프로세스 사이에서 비교할 수 있다.
    base, extra = divmod(a.threads, a.procs)
    split = [base + (1 if k < extra else 0) for k in range(a.procs)]
    tid_bases = [sum(split[:k]) for k in range(a.procs)]
    start_ns = time.perf_counter_ns() + 500_000_000
    stop_ns = start_ns + int(a.duration * 1e9)

    before = op_counts(a.mount)
    wall0 = time.perf_counter()
    if a.procs == 1:
        results = [worker_proc(a, paths, 0, split[0], start_ns, stop_ns)]
    else:
        ctx = multiprocessing.get_context("fork")
        pipes, procs = [], []
        for k in range(a.procs):
            parent, child = ctx.Pipe(duplex=False)
            def target(conn, k=k):
                conn.send(worker_proc(a, paths, tid_bases[k], split[k], start_ns, stop_ns))
                conn.close()
            pr = ctx.Process(target=target, args=(child,))
            pr.start(); child.close()
            pipes.append(parent); procs.append(pr)
        results = [pp.recv() for pp in pipes]
        for pr in procs: pr.join()
    wall = time.perf_counter() - wall0 - 0.5
    after = op_counts(a.mount)
    wire = {k: after.get(k, 0) - before.get(k, 0) for k in set(after) | set(before)}
    flat = [e for r in results for e in r["events"]]  # (tid, path, kind, t, sys, wait)
    n_err = sum(r["errors"] for r in results)
    cn = {k: sum(r["cnt"][k] for r in results) for k in ("lock_timeouts", "failed_requests", "unlocked_opens")}
    real = {"open": sum(r["real"]["open"] for r in results), "close": sum(r["real"]["close"] for r in results)}

    # --- 위험 쌍: 같은 경로, 다른 스레드의 OPEN/CLOSE 시작 시각이 ±5ms 이내 ---
    closes_by_path = {}
    for tid, i, kind, t, s, w, sl in flat:
        if kind == "close":
            closes_by_path.setdefault(i, []).append((t, tid))
    for v in closes_by_path.values():
        v.sort()
    risky_open_sys, risky_pairs = [], 0
    for tid, i, kind, t, s, w, sl in flat:
        if kind != "open":
            continue
        cl = closes_by_path.get(i, [])
        lo = bisect.bisect_left(cl, (t - RISK_WINDOW_NS, -1))
        hi = bisect.bisect_right(cl, (t + RISK_WINDOW_NS, 1 << 30))
        n = sum(1 for _, ctid in cl[lo:hi] if ctid != tid)
        if n:
            risky_pairs += n
            risky_open_sys.append(s)

    opens = [(s, w) for _, _, k, _, s, w, _ in flat if k == "open"]
    closes = [(s, w) for _, _, k, _, s, w, _ in flat if k == "close"]
    # 느린 open 이 있을 때: 느린 경로가 아닌 다른 경로의 open 이 락 때문에 얼마나 기다렸는가
    other_open = [s + w for _, i, k, _, s, w, _ in flat if k == "open" and i != a.slow_path]
    slow_opens = sum(1 for e in flat if e[2] == "open" and e[6])
    # 스레드 시간 중 락을 기다린 비중(OPEN+CLOSE). 평균 몇 개의 스레드가 동시에 기다렸는지로도 환산한다.
    thread_ns = a.threads * a.duration * 1e9
    wait_all = sum(e[5] for e in flat)
    wait_slow = sum(e[5] for e in flat if e[1] == a.slow_path)
    lock_wait = {"frac_total": round(wait_all / thread_ns, 4), "frac_slowpath_file": round(wait_slow / thread_ns, 4),
                 "avg_threads_waiting": round(wait_all / thread_ns * a.threads, 3)}
    all_open_sys = [s for s, _ in opens]
    result = {
        "params": vars(a),
        "env": {"kernel": platform.release(), "python": platform.python_version()},
        "threads_per_proc": split,
        "wall_s": round(wall, 2),
        "ops": {"open": len(opens), "close": len(closes), "errors": n_err},
        "real_syscalls": real,
        "lock_timeouts": cn["lock_timeouts"], "failed_requests": cn["failed_requests"],
        "unlocked_opens": cn["unlocked_opens"],
        "wire_rpc_delta": wire,
        "open_syscall": summarize(all_open_sys),
        "open_total_incl_lock_wait": summarize([s + w for s, w in opens]),
        "close_syscall": summarize([s for s, _ in closes]),
        "close_total_incl_lock_wait": summarize([s + w for s, w in closes]),
        "slow_opens": slow_opens,
        "lock_wait": lock_wait,
        "open_otherpath_incl_lock_wait": summarize(other_open),
        "open_over_1s": sum(1 for v in all_open_sys if v > 1e9),
        "open_over_9s": sum(1 for v in all_open_sys if v > 9e9),
        "risky_pairs_5ms": risky_pairs,
        "risky_open_syscall": summarize(risky_open_sys),
    }
    if a.out:
        with open(a.out, "w") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

    o, ot, c, r = result["open_syscall"], result["open_total_incl_lock_wait"], result["close_syscall"], result["risky_open_syscall"]
    print(f"label={a.label} mode={a.mode} lock={a.lock} procs={a.procs}x{split} files={a.files} duration={a.duration}s kernel={platform.release()}")
    print(f"ops: open={len(opens)} close={len(closes)} errors={n_err}  실제 syscall: {real}  wire RPC delta: {wire}")
    print(f"open  syscall   p50={o['p50_ms']}ms p99={o['p99_ms']}ms max={o['max_ms']}ms  (>1s: {result['open_over_1s']}, >9s: {result['open_over_9s']})")
    print(f"open  +lockwait p50={ot['p50_ms']}ms p99={ot['p99_ms']}ms max={ot['max_ms']}ms")
    if a.lock_timeout_ms > 0:
        print(f"락 대기 제한 {a.lock_timeout_ms}ms/{a.on_timeout}: 시간 초과 {cn['lock_timeouts']}회, 실패 처리한 요청 {cn['failed_requests']}건, 락 없이 연 open {cn['unlocked_opens']}건")
    if a.lock != "none":
        print(f"락 대기: 스레드 시간의 {lock_wait['frac_total']*100:.1f}%(느린 파일 락 {lock_wait['frac_slowpath_file']*100:.1f}%), 평균 {lock_wait['avg_threads_waiting']}개 스레드가 동시에 대기")
    if a.slow_open_ms > 0:
        oo = result["open_otherpath_incl_lock_wait"]
        print(f"느린 open {slow_opens}번({a.slow_open_ms}ms). 다른 경로 open(락 대기 포함) p50={oo['p50_ms']}ms p99={oo['p99_ms']}ms max={oo['max_ms']}ms")
    print(f"close syscall   p50={c['p50_ms']}ms p99={c['p99_ms']}ms max={c['max_ms']}ms")
    print(f"risky pairs(±5ms): {risky_pairs}  risky-open count={r['count']} max={r['max_ms']}ms")
    wire_opens = wire.get("OPEN", 0) + wire.get("OPEN_NOATTR", 0)
    if a.mode == "plain" and len(opens) and wire_opens < 0.5 * len(opens):
        print(f"!! 경고: open {len(opens)}번 중 서버로 나간 OPEN은 {wire_opens}번뿐입니다. "
              "대부분 클라이언트에서 로컬 처리되어 경합이 거의 없습니다(delegation 가능성: NFS_DELEGATIONS=off 확인).")


if __name__ == "__main__":
    sys.exit(main())
