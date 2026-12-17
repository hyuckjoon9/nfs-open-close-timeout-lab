#!/usr/bin/env python3
"""results/run-*.json (05-capture.sh 가 만든 실행 기록)을 라벨별로 묶어 평균 [최소~최대]로 요약한다.

사용: summarize_runs.py [--dir ../results] [--labels a,b,c] [--since YYYYMMDD-HHMMSS] [--markdown]
라벨 순서는 --labels 로 정한다(없으면 알파벳 순).
"""
import argparse, glob, json, os, statistics as st


def get(d, path, default=None):
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


METRICS = [  # (표시 이름, JSON 경로, 형식)
    ("실행 횟수(n)", None, "{:.0f}"),
    ("open 호출(앱)", "measure.ops.open", "{:.0f}"),
    ("서버로 나간 OPEN", "analysis.open_calls", "{:.0f}"),
    ("서버로 나간 CLOSE", "analysis.close_calls", "{:.0f}"),
    ("낡은 CLOSE 확정", "analysis.stale.확정.n", "{:.0f}"),
    ("낡은 CLOSE 후보", "analysis.stale.후보.n", "{:.0f}"),
    ("낡은 CLOSE 판정 불가", "analysis.stale.판정 불가.n", "{:.0f}"),
    ("낡은 CLOSE 비율(%)", "analysis.stale_rate", "pct"),
    ("낡은 CLOSE에 OK 응답(게이트)", "analysis.stale_ok", "{:.0f}"),
    ("OLD_STATEID 응답", "analysis.old_stateid", "{:.0f}"),
    ("BAD_STATEID 응답", "analysis.bad_stateid", "{:.0f}"),
    ("open syscall p99 (ms)", "measure.open_syscall.p99_ms", "{:.3f}"),
    ("open syscall 최대 (ms)", "measure.open_syscall.max_ms", "{:.3f}"),
    ("open 락대기 포함 p99 (ms)", "measure.open_total_incl_lock_wait.p99_ms", "{:.3f}"),
    ("open 락대기 포함 최대 (ms)", "measure.open_total_incl_lock_wait.max_ms", "{:.3f}"),
    ("close 락대기 포함 최대 (ms)", "measure.close_total_incl_lock_wait.max_ms", "{:.3f}"),
    ("앱 오류(open 실패 등)", "measure.ops.errors", "{:.0f}"),
]
# 실험별 추가 지표(해당 값이 있는 라벨에서만 표시)
EXTRA = [
    ("락 대기 비중(스레드 시간 대비)", "measure.lock_wait.frac_total", "{:.4f}"),
    ("느린 파일 락 대기 비중", "measure.lock_wait.frac_slowpath_file", "{:.4f}"),
    ("평균 동시 대기 스레드 수", "measure.lock_wait.avg_threads_waiting", "{:.3f}"),
    ("락 없이 연 open(대조군)", "measure.unlocked_opens", "{:.0f}"),
    ("느린 open 횟수", "measure.slow_opens", "{:.0f}"),
    ("다른 경로 open(락대기 포함) p50 (ms)", "measure.open_otherpath_incl_lock_wait.p50_ms", "{:.3f}"),
    ("다른 경로 open(락대기 포함) p99 (ms)", "measure.open_otherpath_incl_lock_wait.p99_ms", "{:.3f}"),
    ("다른 경로 open(락대기 포함) 최대 (ms)", "measure.open_otherpath_incl_lock_wait.max_ms", "{:.3f}"),
    ("실제 open syscall", "measure.real_syscalls.open", "{:.0f}"),
    ("실제 close syscall", "measure.real_syscalls.close", "{:.0f}"),
    ("락 타임아웃 횟수", "measure.lock_timeouts", "{:.0f}"),
    ("요청 실패(락 타임아웃 후 포기)", "measure.failed_requests", "{:.0f}"),
]


def fmt(vals, f):
    vals = [v for v in vals if v is not None]
    if not vals:
        return "-"
    if f == "pct":
        vals = [v * 100 for v in vals]; f = "{:.1f}"
    m = f.format(st.mean(vals))
    if len(vals) == 1:
        return m
    return f"{m} [{f.format(min(vals))}~{f.format(max(vals))}]"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "results"))
    ap.add_argument("--labels", help="쉼표로 구분한 라벨(표시 순서)")
    ap.add_argument("--since", help="이 시각(YYYYMMDD-HHMMSS) 이후의 기록만")
    ap.add_argument("--measure-only", action="store_true", help="run-*.json 대신 measure-*.json(패킷 분석 없는 지연 측정)을 읽는다")
    ap.add_argument("--markdown", action="store_true", help="마크다운 표로 출력")
    a = ap.parse_args()

    groups = {}
    pat, off = ("measure-*.json", 8) if a.measure_only else ("run-*.json", 4)
    for f in sorted(glob.glob(os.path.join(a.dir, pat))):
        ts = os.path.basename(f)[off:off + 15]
        if a.since and ts < a.since:
            continue
        d = json.load(open(f))
        if a.measure_only:
            d = {"label": (d.get("params") or {}).get("label"), "measure": d}
        groups.setdefault(d.get("label") or "(라벨 없음)", []).append(d)
    labels = [x for x in a.labels.split(",")] if a.labels else sorted(groups)
    labels = [l for l in labels if l in groups]
    if not labels:
        raise SystemExit("요약할 실행 기록이 없습니다")

    rows = list(METRICS) + [m for m in EXTRA if any(get(d, m[1]) is not None for l in labels for d in groups[l])]
    table = []
    for name, path, f in rows:
        if path is None:
            table.append([name] + [str(len(groups[l])) for l in labels])
        else:
            table.append([name] + [fmt([get(d, path) for d in groups[l]], f) for l in labels])
    header = ["지표"] + labels
    if a.markdown:
        print("| " + " | ".join(header) + " |")
        print("|" + "---|" * len(header))
        for r in table:
            print("| " + " | ".join(r) + " |")
    else:
        w = [max(len(str(r[i])) for r in [header] + table) for i in range(len(header))]
        for r in [header] + table:
            print("  ".join(str(c).ljust(w[i]) for i, c in enumerate(r)))
    print("\n표기: 평균 [최소~최대]. 값이 없으면 '-'.")


if __name__ == "__main__":
    main()
