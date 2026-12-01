"""内容寻址证据的存取与保留策略。

相同内容的证据按 SHA-256 校验值归并到 ``evidence_blobs``，各张领样单在
``run_evidence`` 中只保留原单号与校验值引用。所有写入与回收都在单事务内按
"先锁 blob、再动引用" 的固定顺序进行，使签发与清理并发时也不会出现悬空引用。

迁移窗口内旧表仍带内嵌 ``evidence`` 列时，预备步骤先把该列放宽为可空，因此新
签发只写 (run_id, checksum) 引用即可，无需双写；迁移分批把旧列清空，最后删列。
"""
from sqlalchemy import JSON, Column, MetaData, String, Table, func, select, text
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DatabaseError

from src.encoding import checksum, now_ms
from src.models import blobs, metadata, results, retention_jobs, runs


# 仅迁移期使用的旧表视图：证据曾直接内嵌在 run_evidence.evidence 列。
# none_as_null=True：迁移清空时 Python None 必须落为 SQL NULL，
# 而不是 JSON 字面量 'null'，否则 IS NOT NULL 过滤会永久命中同一行。
_legacy_meta = MetaData()
legacy_results = Table(
    "run_evidence", _legacy_meta,
    Column("run_id", String(36), primary_key=True),
    Column("checksum", String(64)),
    Column("evidence", JSON(none_as_null=True)),
)

# 按库名缓存内嵌列探测结果，避免每条签发都做一次 DDL 探测。
_inline_cache: dict[str, bool] = {}

MIGRATION_JOB = "evidence_dedup_migration"
PURGE_JOB_PREFIX = "evidence_purge"
CHECKSUM_INDEX = "run_evidence_checksum_idx"
BLOB_FK = "fk_run_evidence_blob_checksum"


def purge_job_key(before_date: str) -> str:
    """每个清理周期（按截止日期）一条独立台账，互不影响且各自可续跑。"""
    return f"{PURGE_JOB_PREFIX}:{before_date}"


class JobState:
    RUNNING = "running"
    DONE = "done"


# ---------------------------------------------------------------- 结构探测

def _schema_name(connection) -> str:
    return connection.engine.url.database or ""


def _table_columns(connection, table: str) -> dict[str, dict]:
    """返回 {列名: 行字典}，屏蔽 MySQL(SHOW COLUMNS 的 Field) 与 SQLite 差异。"""
    if connection.dialect.name == "sqlite":
        return {row["name"]: dict(row) for row in connection.exec_driver_sql(
            f"PRAGMA table_info({table})"
        ).mappings()}
    return {row["Field"]: dict(row) for row in connection.exec_driver_sql(
        f"SHOW COLUMNS FROM {table}"
    ).mappings()}


def inline_column_present(connection) -> bool:
    """run_evidence 是否仍带旧版内嵌 evidence 列（结果按库缓存）。"""
    key = _schema_name(connection)
    cached = _inline_cache.get(key)
    if cached is not None:
        return cached
    found = "evidence" in _table_columns(connection, "run_evidence")
    _inline_cache[key] = found
    return found


def invalidate_inline_cache(connection) -> None:
    """删列后让其他长连接进程的探测缓存自愈。"""
    _inline_cache.pop(_schema_name(connection), None)


def _index_exists(connection, index_name: str) -> bool:
    row = connection.execute(text(
        "SELECT 1 FROM information_schema.statistics "
        "WHERE table_schema = :schema AND table_name = 'run_evidence' "
        "AND index_name = :name LIMIT 1"
    ), {"schema": _schema_name(connection), "name": index_name}).first()
    return row is not None


def _constraint_exists(connection, constraint_name: str) -> bool:
    row = connection.execute(text(
        "SELECT 1 FROM information_schema.table_constraints "
        "WHERE table_schema = :schema AND table_name = 'run_evidence' "
        "AND constraint_name = :name LIMIT 1"
    ), {"schema": _schema_name(connection), "name": constraint_name}).first()
    return row is not None


def ensure_schema(connection) -> None:
    """新建内容寻址表与台账；旧库则把内嵌列转为可空并补齐索引。"""
    metadata.create_all(connection)
    if inline_column_present(connection):
        prepare_legacy_schema(connection)


def prepare_legacy_schema(connection) -> None:
    """迁移预备：内嵌列放宽为可空（新引用行允许暂不写内嵌证据）。"""
    columns = _table_columns(connection, "run_evidence")
    evidence_col = columns.get("evidence")
    if evidence_col is not None and str(evidence_col.get("Null", "")).upper() == "NO":
        connection.exec_driver_sql(
            "ALTER TABLE run_evidence MODIFY evidence JSON NULL"
        )
    if not _index_exists(connection, CHECKSUM_INDEX):
        connection.exec_driver_sql(
            f"CREATE INDEX {CHECKSUM_INDEX} ON run_evidence (checksum)"
        )


def finalize_legacy_schema(connection) -> bool:
    """迁移收尾：删除内嵌列并补上 blob 外键。返回本次是否真的删了列。"""
    if not inline_column_present(connection):
        return False
    pending = connection.execute(
        select(func.count()).select_from(legacy_results)
        .where(legacy_results.c.evidence.is_not(None))
    ).scalar_one()
    if pending:
        raise RuntimeError(f"还有 {pending} 行内嵌证据未迁移，不能删除旧列")
    connection.exec_driver_sql("ALTER TABLE run_evidence DROP COLUMN evidence")
    invalidate_inline_cache(connection)
    if not _constraint_exists(connection, BLOB_FK):
        connection.exec_driver_sql(
            f"ALTER TABLE run_evidence ADD CONSTRAINT {BLOB_FK} "
            "FOREIGN KEY (checksum) REFERENCES evidence_blobs (checksum)"
        )
    return True


# ---------------------------------------------------------------- 签发与回读

def _upsert_blob(connection, digest: str, evidence: dict) -> None:
    """幂等写入内容寻址证据；重试时不重复存已归并的 blob。"""
    values = {"checksum": digest, "evidence": evidence, "created_at_ms": now_ms()}
    if connection.dialect.name == "postgresql":
        statement = pg_insert(blobs).values(**values).on_conflict_do_nothing(
            index_elements=[blobs.c.checksum])
    else:
        statement = mysql_insert(blobs).values(**values).on_duplicate_key_update(
            checksum=blobs.c.checksum)
    connection.execute(statement)


def store_evidence(connection, run_id: str, evidence: dict) -> str:
    """在调用方事务内归并证据并登记本单引用，返回校验值。

    blob 与引用同事务提交：单一旦签发成功，证据立即可读；任何一步失败整体回滚。
    迁移窗口内旧内嵌列已被放宽为可空，只写 (run_id, checksum) 即可同时兼容
    删列前后的表结构，无需双写。
    """
    digest = checksum(evidence)
    _upsert_blob(connection, digest, evidence)
    connection.execute(results.insert().values(run_id=run_id, checksum=digest))
    return digest


def evidence_for_run(connection, run_id: str) -> dict | None:
    row = connection.execute(
        select(blobs.c.evidence).select_from(
            results.join(blobs, results.c.checksum == blobs.c.checksum)
        ).where(results.c.run_id == run_id)
    ).first()
    return row[0] if row else None


def evidence_map(connection, run_ids: list[str]) -> dict[str, dict]:
    if not run_ids:
        return {}
    rows = connection.execute(
        select(results.c.run_id, blobs.c.evidence).select_from(
            results.join(blobs, results.c.checksum == blobs.c.checksum)
        ).where(results.c.run_id.in_(run_ids))
    ).all()
    return {row[0]: row[1] for row in rows}


def checksum_map(connection, run_ids: list[str]) -> dict[str, str]:
    if not run_ids:
        return {}
    rows = connection.execute(
        select(results.c.run_id, results.c.checksum).where(results.c.run_id.in_(run_ids))
    ).all()
    return {row[0]: row[1] for row in rows}


def legacy_inline_evidence(connection, run_ids: list[str]) -> dict:
    """迁移窗口内尚未清空内嵌列的旧单，仍可从内嵌列回读。

    若迁移在另一个进程删了列而本进程缓存仍为"存在"，查询会报错；此时清掉
    缓存并回退为空（这些单已全部走 blob 路径），实现自愈。
    """
    if not run_ids or not inline_column_present(connection):
        return {}
    try:
        rows = connection.execute(
            select(legacy_results.c.run_id, legacy_results.c.evidence)
            .where(legacy_results.c.run_id.in_(run_ids),
                   legacy_results.c.evidence.is_not(None))
        ).all()
    except DatabaseError:
        invalidate_inline_cache(connection)
        return {}
    return {row[0]: row[1] for row in rows}


# ---------------------------------------------------------------- 在线迁移

def migrate_legacy_batch(connection, batch_size: int) -> tuple[int, bool]:
    """迁移一批旧版内嵌证据到内容寻址 blob。

    返回 (本批迁移行数, 是否还有遗留行)。逐行幂等：blob 用 upsert 去重，
    引用已存在则刷新校验值；旧证据列清空但暂不删列，读路径照常回读。
    """
    legacy_rows = connection.execute(
        select(legacy_results.c.run_id, legacy_results.c.evidence)
        .where(legacy_results.c.evidence.is_not(None))
        .order_by(legacy_results.c.run_id)
        .limit(batch_size)
    ).mappings().all()
    for row in legacy_rows:
        digest = checksum(row["evidence"])
        _upsert_blob(connection, digest, row["evidence"])
        if connection.dialect.name == "postgresql":
            connection.execute(pg_insert(results).values(
                run_id=row["run_id"], checksum=digest,
            ).on_conflict_do_nothing(index_elements=[results.c.run_id]))
        else:
            connection.execute(mysql_insert(results).values(
                run_id=row["run_id"], checksum=digest,
            ).on_duplicate_key_update(checksum=digest))
        connection.execute(
            legacy_results.update().where(
                legacy_results.c.run_id == row["run_id"]
            ).values(evidence=None)
        )
    remaining = connection.execute(
        select(func.count()).select_from(legacy_results)
        .where(legacy_results.c.evidence.is_not(None))
    ).scalar_one()
    return len(legacy_rows), remaining > 0


# ---------------------------------------------------------------- 到期清理

def purge_runs_before(connection, cutoff_ms: int, batch_size: int) -> tuple[int, bool]:
    """删除指定时间前签发的领样单及其引用，返回 (本批删除数, 是否还有)。

    run_evidence 随外键 ON DELETE CASCADE 一并删除（旧库无外键时显式补删）；
    删除后这些单不再提供证据。按主键有序、分批提交，天然支持中断续跑。
    """
    batch = [row[0] for row in connection.execute(
        select(runs.c.id).where(runs.c.created_at_ms < cutoff_ms)
        .order_by(runs.c.id).limit(batch_size)
    ).all()]
    if batch:
        # 显式删除引用；旧库无外键级联时也能保证不残留，存在级联时同样安全。
        # 只涉及 run_id 主键，与内嵌列是否还在无关。
        connection.execute(results.delete().where(results.c.run_id.in_(batch)))
        connection.execute(runs.delete().where(runs.c.id.in_(batch)))
    remaining = connection.execute(
        select(func.count()).select_from(runs).where(runs.c.created_at_ms < cutoff_ms)
    ).scalar_one()
    return len(batch), remaining > 0


def reclaim_orphan_blobs(connection, batch_size: int,
                         after_checksum: str | None = None) -> tuple[int, str | None]:
    """回收没有任何领样单引用的证据 blob（键集分页，单事务一批）。

    返回 (本批回收数, 下一页游标)；游标为 None 表示已扫完全部 blob。
    固定先锁 blob 行、再以加锁方式确认无引用，与签发路径的加锁顺序一致，
    因此清理最后一张旧单与新单写入相同证据并发时，要么引用先到（blob 保留、
    新单可读），要么回收先完成（签发事务随后自行 upsert blob，同样可读）。
    """
    query = select(blobs.c.checksum).order_by(blobs.c.checksum).limit(batch_size)
    if after_checksum is not None:
        query = query.where(blobs.c.checksum > after_checksum)
    candidates = [row[0] for row in connection.execute(query).all()]
    reclaimed = 0
    for digest in candidates:
        locked = connection.execute(
            select(blobs.c.checksum).where(blobs.c.checksum == digest).with_for_update()
        ).first()
        if locked is None:
            continue
        referenced = connection.execute(
            select(results.c.run_id).where(results.c.checksum == digest)
            .with_for_update().limit(1)
        ).first()
        if referenced is None:
            connection.execute(blobs.delete().where(blobs.c.checksum == digest))
            reclaimed += 1
    next_cursor = candidates[-1] if len(candidates) == batch_size else None
    return reclaimed, next_cursor


# ---------------------------------------------------------------- 作业台账

def start_job(connection, job: str) -> dict | None:
    """续跑或新建维护作业。已完成则返回 None；中断中的作业返回断点行。"""
    now = now_ms()
    row = connection.execute(
        select(retention_jobs).where(retention_jobs.c.job == job)
    ).mappings().first()
    if row is not None:
        if row["state"] == JobState.DONE:
            return None
        connection.execute(retention_jobs.update().where(
            retention_jobs.c.job == job
        ).values(state=JobState.RUNNING, updated_at_ms=now))
        return dict(row)
    connection.execute(retention_jobs.insert().values(
        job=job, state=JobState.RUNNING, cursor=None, processed=0, reclaimed=0,
        started_at_ms=now, updated_at_ms=now,
    ))
    return {"job": job, "state": JobState.RUNNING, "cursor": None,
            "processed": 0, "reclaimed": 0}


def progress_job(connection, job: str, processed: int = 0, reclaimed: int = 0) -> None:
    connection.execute(retention_jobs.update().where(
        retention_jobs.c.job == job
    ).values(
        processed=retention_jobs.c.processed + processed,
        reclaimed=retention_jobs.c.reclaimed + reclaimed,
        updated_at_ms=now_ms(),
    ))


def finish_job(connection, job: str, summary: dict) -> None:
    connection.execute(retention_jobs.update().where(
        retention_jobs.c.job == job
    ).values(state=JobState.DONE, finished_at_ms=now_ms(),
             updated_at_ms=now_ms(), summary=summary))


def job_status(job: str, db_engine) -> dict | None:
    with db_engine.connect() as connection:
        row = connection.execute(
            select(retention_jobs).where(retention_jobs.c.job == job)
        ).mappings().first()
        return dict(row) if row else None


def list_jobs_with_prefix(db_engine, prefix: str) -> list[dict]:
    """列出某类维护作业的全部周期记录（如历次月底清理）。"""
    with db_engine.connect() as connection:
        rows = connection.execute(
            select(retention_jobs).where(
                retention_jobs.c.job.like(f"{prefix}%")
            ).order_by(retention_jobs.c.started_at_ms.desc())
        ).mappings()
        return [dict(row) for row in rows]


def storage_counters(connection) -> dict:
    return {
        "blobs": connection.execute(select(func.count()).select_from(blobs)).scalar_one(),
        "references": connection.execute(select(func.count()).select_from(results)).scalar_one(),
        "runs": connection.execute(select(func.count()).select_from(runs)).scalar_one(),
    }
