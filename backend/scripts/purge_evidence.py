"""月底留证空间清理。

* 删除指定日期（UTC 零点）前签发的领样单，删除后这些单不再提供证据；
* 随后回收没有任何领样单引用的内容寻址证据 blob；
* 全程分批、断点续跑、重试幂等：作业状态记录在 retention_jobs；
* 与在线签发并发安全：固定先锁 blob 再确认引用，新单写入相同证据后
  该 blob 不会被回收，新单一签发即可读到证据。

用法（容器内 /app 下）：
    python -m scripts.purge_evidence --before-date 2026-11-30
    python -m scripts.purge_evidence --before-date 2026-11-30 --batch-size 100
    python -m scripts.purge_evidence --status
    python -m scripts.purge_evidence --reclaim-only
"""
import argparse
import json
from datetime import datetime, timezone

from src.database import engine
from src.constants import Action
from src.repositories import evidence as repo
from src.repositories.audit import record


def _ensure_schema(connection) -> None:
    repo.ensure_schema(connection)


def parse_cutoff(date_text: str) -> int:
    """YYYY-MM-DD（UTC）→ 毫秒时间戳；该日零点前签发的单将被清除。"""
    day = datetime.strptime(date_text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(day.timestamp() * 1000)


def purge(before_date: str, batch_size: int, actor: str) -> dict:
    cutoff_ms = parse_cutoff(before_date)
    job = repo.purge_job_key(before_date)  # 每个清理周期独立台账
    with engine.begin() as connection:
        _ensure_schema(connection)
        start = repo.start_job(connection, job)
    if start is None:
        return {"status": "already_done", "before_date": before_date, **_snapshot()}

    purged = 0
    while True:
        with engine.begin() as connection:
            removed, has_more = repo.purge_runs_before(connection, cutoff_ms, batch_size)
            purged += removed
            repo.progress_job(connection, job, processed=removed)
            if not has_more:
                record(connection, actor, Action.PURGE, job)
                break

    reclaimed = _reclaim_loop(batch_size, actor, job)
    with engine.begin() as connection:
        repo.finish_job(connection, job, {
            "before_date": before_date,
            "cutoff_ms": cutoff_ms,
            "purged_runs": purged,
            "reclaimed_blobs": reclaimed,
        })
    return {
        "status": "done", "before_date": before_date,
        "purged_runs": purged, "reclaimed_blobs": reclaimed, **_snapshot(),
    }


def reclaim_only(batch_size: int, actor: str) -> dict:
    """单独回收无单使用的证据（幂等，可随时重复执行，不挂清理周期台账）。"""
    with engine.begin() as connection:
        _ensure_schema(connection)
    reclaimed = _reclaim_loop(batch_size, actor, job=None)
    return {"status": "done", "reclaimed_blobs": reclaimed, **_snapshot()}


def _reclaim_loop(batch_size: int, actor: str, job: str | None) -> int:
    """键集分页扫完全部 blob；每批独立事务，中断后重跑从头再扫依然幂等。"""
    total = 0
    cursor = None
    while True:
        with engine.begin() as connection:
            reclaimed, cursor = repo.reclaim_orphan_blobs(
                connection, batch_size, after_checksum=cursor)
            total += reclaimed
            if reclaimed:
                if job is not None:
                    repo.progress_job(connection, job, reclaimed=reclaimed)
                record(connection, actor, Action.RECLAIM,
                        job or "evidence_reclaim")
        if cursor is None:
            break
    return total


def _snapshot() -> dict:
    with engine.connect() as connection:
        return repo.storage_counters(connection)


def main() -> None:
    parser = argparse.ArgumentParser(description="到期领样单清理与无引用证据回收")
    parser.add_argument("--before-date", help="清除该日期（UTC 零点）前签发的单，格式 YYYY-MM-DD")
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--actor", default="admin@demo.local")
    parser.add_argument("--reclaim-only", action="store_true", help="只回收无引用证据，不删单")
    parser.add_argument("--status", action="store_true", help="只查看作业与存储状态")
    args = parser.parse_args()

    if args.status:
        print(json.dumps({
            "jobs": repo.list_jobs_with_prefix(engine, repo.PURGE_JOB_PREFIX),
            "counters": _snapshot(),
        }, ensure_ascii=False, default=str))
        return
    if args.reclaim_only:
        result = reclaim_only(args.batch_size, args.actor)
    else:
        if not args.before_date:
            parser.error("非 --reclaim-only/--status 模式必须提供 --before-date")
        result = purge(args.before_date, args.batch_size, args.actor)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
