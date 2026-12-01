from sqlalchemy import and_, or_, select

from src.constants import Action, LEASE_MS, MAX_ATTEMPTS, Status
from src.database import engine
from src.encoding import new_id, now_ms
from src.models import inputs, runs
from src.repositories import evidence as evidence_repo
from src.repositories.audit import record


public = [column for column in runs.c if column.name not in {"claim", "lease_at_ms"}]


def enqueue(batch_id: str, actor: str):
    row = {
        "id": new_id(), "input_id": batch_id, "actor": actor,
        "status": Status.QUEUED, "attempts": 0, "created_at_ms": now_ms(),
    }
    with engine.begin() as connection:
        connection.execute(runs.insert().values(**row))
        record(connection, actor, Action.QUEUE, row["id"])
    return row


def claim_next():
    with engine.begin() as connection:
        now = now_ms()
        claimable = or_(
            runs.c.status == Status.QUEUED,
            and_(runs.c.status == Status.RUNNING, runs.c.lease_at_ms <= now),
        )
        query = select(runs).where(claimable).order_by(runs.c.created_at_ms, runs.c.id)
        row = connection.execute(query.limit(1).with_for_update(skip_locked=True)).mappings().first()
        if row is None:
            return None
        if row["attempts"] >= MAX_ATTEMPTS:
            connection.execute(runs.update().where(runs.c.id == row["id"]).values(
                status=Status.FAILED, finished_at_ms=now, claim=None, lease_at_ms=None,
                error="Execution lease expired repeatedly",
            ))
            record(connection, row["actor"], Action.COMPLETE, row["id"])
            return None
        claim = new_id()
        connection.execute(runs.update().where(runs.c.id == row["id"]).values(
            status=Status.RUNNING, attempts=row["attempts"] + 1, claim=claim, lease_at_ms=now + LEASE_MS,
        ))
        payload = connection.execute(select(inputs.c.payload).where(inputs.c.id == row["input_id"])).scalar_one()
        return row["id"], claim, row["actor"], payload


def finish(run_id: str, claim: str, actor: str, evidence=None, error=None) -> bool:
    with engine.begin() as connection:
        statement = runs.update().where(
            runs.c.id == run_id, runs.c.claim == claim, runs.c.status == Status.RUNNING,
        ).values(
            status=Status.FAILED if error else Status.SUCCEEDED, finished_at_ms=now_ms(),
            claim=None, lease_at_ms=None, error=error,
        )
        if connection.execute(statement).rowcount != 1:
            return False
        if error is None:
            # blob 归并与引用登记同事务提交：签发成功即可读到证据。
            evidence_repo.store_evidence(connection, run_id, evidence)
        record(connection, actor, Action.COMPLETE, run_id)
        return True


def _attach_evidence(connection, rows: list[dict]) -> list[dict]:
    run_ids = [row["id"] for row in rows]
    checksums = evidence_repo.checksum_map(connection, run_ids)
    payloads = evidence_repo.evidence_map(connection, run_ids)
    # 迁移窗口内尚未归并的旧单仍以内嵌证据列提供回读（含删列后的缓存自愈）。
    inline = evidence_repo.legacy_inline_evidence(connection, run_ids)
    for row in rows:
        run_id = row["id"]
        row["checksum"] = checksums.get(run_id)
        row["evidence"] = payloads.get(run_id, inline.get(run_id))
    return rows


def get_run(run_id: str):
    query = select(*public).where(runs.c.id == run_id)
    with engine.connect() as connection:
        row = connection.execute(query).mappings().first()
        if row is None:
            return None
        return _attach_evidence(connection, [dict(row)])[0]


def list_runs(limit: int, offset: int):
    query = select(*public).order_by(runs.c.created_at_ms.desc(), runs.c.id.desc())
    with engine.connect() as connection:
        rows = [dict(row) for row in connection.execute(query.limit(limit).offset(offset)).mappings()]
        return _attach_evidence(connection, rows)
