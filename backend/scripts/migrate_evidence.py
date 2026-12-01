"""旧版内嵌证据 → 内容寻址 blob 的在线迁移。

特性：
* 在线执行：迁移期间签发与回读照常——预备阶段把内嵌列放宽为可空，
  迁移窗口内新签发只写 (run_id, checksum) 引用，无需双写；
* 幂等可续跑：进度记录在 retention_jobs，blob 用 upsert 去重，重试不重复存；
* 全部迁移完成后可选删除旧内嵌列并补 blob 外键，腾出留证空间。

用法（容器内 /app 下）：
    python -m scripts.migrate_evidence --batch-size 200
    python -m scripts.migrate_evidence --drop-legacy-column
    python -m scripts.migrate_evidence --drop-column-only
    python -m scripts.migrate_evidence --status
"""
import argparse
import json

from src.constants import Action
from src.database import engine
from src.repositories import evidence as repo
from src.repositories.audit import record


def migrate(batch_size: int, actor: str, drop_legacy_column: bool) -> dict:
    with engine.begin() as connection:
        # 新建 blob/台账表；旧库则放宽内嵌列、补索引，新签发即可只写引用。
        repo.ensure_schema(connection)
        has_inline = repo.inline_column_present(connection)
        job = repo.start_job(connection, repo.MIGRATION_JOB)
    if job is None:
        return {"status": "already_done", **_snapshot()}
    if not has_inline:
        # 新部署或此前已删列：没有内嵌证据可迁，直接收尾。
        with engine.begin() as connection:
            repo.finish_job(connection, repo.MIGRATION_JOB,
                            {"migrated": 0, "legacy_column": "absent"})
            record(connection, actor, Action.MIGRATE, repo.MIGRATION_JOB)
        return {"status": "done", "migrated": 0, **_snapshot()}

    total_migrated = 0
    while True:
        with engine.begin() as connection:
            moved, has_more = repo.migrate_legacy_batch(connection, batch_size)
            total_migrated += moved
            repo.progress_job(connection, repo.MIGRATION_JOB, processed=moved)
            if not has_more:
                column_dropped = False
                if drop_legacy_column:
                    column_dropped = repo.finalize_legacy_schema(connection)
                repo.finish_job(connection, repo.MIGRATION_JOB, {
                    "migrated": total_migrated,
                    "legacy_column_dropped": column_dropped,
                })
                record(connection, actor, Action.MIGRATE, repo.MIGRATION_JOB)
                break
    return {
        "status": "done", "migrated": total_migrated,
        "legacy_column_dropped": drop_legacy_column, **_snapshot(),
    }


def drop_legacy_column(actor: str) -> dict:
    """迁移完成后单独执行的旧列回收，可安全重复运行。"""
    with engine.begin() as connection:
        repo.ensure_schema(connection)
        if not repo.inline_column_present(connection):
            return {"status": "absent", **_snapshot(connection=connection)}
        dropped = repo.finalize_legacy_schema(connection)
        record(connection, actor, Action.MIGRATE, repo.MIGRATION_JOB)
    return {"status": "dropped" if dropped else "absent", **_snapshot()}


def _snapshot(connection=None) -> dict:
    if connection is not None:
        return repo.storage_counters(connection)
    with engine.connect() as own:
        return repo.storage_counters(own)


def main() -> None:
    parser = argparse.ArgumentParser(description="在线归并旧版内嵌证据")
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--actor", default="admin@demo.local")
    parser.add_argument("--drop-legacy-column", action="store_true",
                        help="迁移完成后立即删除旧内嵌证据列并补外键")
    parser.add_argument("--drop-column-only", action="store_true",
                        help="仅执行旧列删除（要求迁移已全部完成）")
    parser.add_argument("--status", action="store_true", help="只查看作业与存储状态")
    args = parser.parse_args()

    if args.status:
        print(json.dumps({
            "job": repo.job_status(repo.MIGRATION_JOB, engine),
            "counters": _snapshot(),
        }, ensure_ascii=False, default=str))
        return
    if args.drop_column_only:
        result = drop_legacy_column(args.actor)
    else:
        result = migrate(args.batch_size, args.actor, args.drop_legacy_column)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
