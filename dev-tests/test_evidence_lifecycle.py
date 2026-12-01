"""内容寻址证据归并 / 迁移 / 清理 / 回收的端到端集成测试。

针对本地 MariaDB（127.0.0.1:13306）运行，使用两个库：
  scenario         —— 新结构：签发、归并、清理、回收、并发
  scenario_legacy  —— 旧结构（内嵌证据列）：在线迁移与中断续跑
"""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

os.environ.setdefault("COMPOSE_PROJECT_NAME", "xuzhe-34-prefix-ledger")
os.environ.setdefault("JWT_SECRET", "local-demo-signing-secret-at-least-32-chars")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("DB_DRIVER", "mysql+pymysql")
os.environ.setdefault("DB_USER", "scenario")
os.environ.setdefault("DB_PASSWORD", "local-scenario-2026")
os.environ.setdefault("DB_HOST", "127.0.0.1")
os.environ.setdefault("DB_PORT", "13306")
os.environ.setdefault("DB_NAME", "scenario")
os.environ.setdefault("DEMO_PASSWORD", "Xuzhe-lab-2026")

BACKEND = "/workspace/backend"
sys.path.insert(0, BACKEND)

from sqlalchemy import create_engine, func, select, text  # noqa: E402

from src.database import engine  # noqa: E402
from src.encoding import checksum, new_id, now_ms  # noqa: E402
from src.models import blobs, metadata, results, retention_jobs, runs, inputs, users  # noqa: E402
from src.repositories import evidence as repo  # noqa: E402
from src.repositories.runs import finish, get_run, list_runs  # noqa: E402
from src.security.passwords import hash_password  # noqa: E402


PASS = 0
FAIL = 0

# 清理剧本的分界：2026-11-30 UTC 零点。旧单固定签在 11 月，新单签在当前时刻。
CUTOFF_2026_11_30 = int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)
OLD_RUN_TS = int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp() * 1000)


def check(name: str, condition: bool, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name} {detail}")


def reset_database(name: str):
    admin = create_engine(
        f"mysql+pymysql://scenario:local-scenario-2026@127.0.0.1:13306/scenario")
    with admin.begin() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        conn.execute(text(f"CREATE DATABASE {name} CHARACTER SET utf8mb4"))
    admin.dispose()


def seed_prerequisites(conn):
    for email, role in (("operator@demo.local", "operator"),
                        ("admin@demo.local", "admin")):
        conn.execute(users.insert().values(
            email=email, role=role, password_hash=hash_password("pw")))
    conn.execute(inputs.insert().values(
        id="batch-1", label="t", owner="operator@demo.local",
        checksum="x", payload={"actions": []}, is_demo=False, created_at_ms=now_ms()))


def issue_run(conn, run_id: str, evidence: dict, created_at_ms: int):
    conn.execute(runs.insert().values(
        id=run_id, input_id="batch-1", actor="operator@demo.local",
        status="running", created_at_ms=created_at_ms, attempts=1,
        claim="claim", lease_at_ms=now_ms() + 60_000))
    digest = repo.store_evidence(conn, run_id, evidence)
    conn.execute(runs.update().where(runs.c.id == run_id).values(
        status="succeeded", claim=None, lease_at_ms=None,
        finished_at_ms=now_ms()))
    return digest


# ------------------------------------------------------------ 1. 新结构行为

def test_new_schema():
    print("[1] 新结构：签发即读、相同内容只存一份、各单保留原单号与校验值")
    reset_database("scenario")
    metadata.create_all(engine)
    with engine.begin() as conn:
        seed_prerequisites(conn)

    ev_a = {"trail": [{"step": 1, "action": "lookup"}], "stock": [], "k": "a"}
    ev_b = json.loads(json.dumps(ev_a))  # 内容完全相同的另一份
    ev_c = {"trail": [], "stock": [{"code": "MUSK"}], "k": "c"}
    t0 = OLD_RUN_TS
    with engine.begin() as conn:
        d1 = issue_run(conn, "run-old-1", ev_a, t0)
        d2 = issue_run(conn, "run-old-2", ev_b, t0 + 1000)
        d3 = issue_run(conn, "run-new-1", ev_c, now_ms())

    check("相同证据归并为同一校验值", d1 == d2 == checksum(ev_a))
    check("不同证据各自独立", d3 != d1)
    with engine.connect() as conn:
        blob_count = conn.execute(select(func.count()).select_from(blobs)).scalar_one()
        ref_count = conn.execute(select(func.count()).select_from(results)).scalar_one()
    check("blob 只存 2 份（3 张单、2 种内容）", blob_count == 2, f"got {blob_count}")
    check("3 张单各保留自己的引用行", ref_count == 3)

    r1 = get_run("run-old-1")
    r2 = get_run("run-old-2")
    check("原单号不变且各自回读到证据",
          r1["id"] == "run-old-1" and r1["evidence"] == ev_a
          and r2["id"] == "run-old-2" and r2["evidence"] == ev_b)
    check("各单回读的校验值一致且正确",
          r1["checksum"] == d1 and r2["checksum"] == d2 and r1["checksum"] == r2["checksum"])
    listed = {row["id"]: row for row in list_runs(50, 0)}
    check("列表接口同样带证据与校验值",
          all(listed[r]["evidence"] is not None for r in listed) and len(listed) == 3)

    # 重试签发不重复存：模拟 worker 重入同一 run 的 finish（同 run_id 冲突即整体回滚）
    try:
        with engine.begin() as conn:
            repo.store_evidence(conn, "run-old-1", ev_a)
        check("重复引用被主键阻止（无重复存储）", False)
    except Exception:
        check("重复引用被主键阻止（无重复存储）", True)
    with engine.connect() as conn:
        blob_count = conn.execute(select(func.count()).select_from(blobs)).scalar_one()
    check("回滚后 blob 数量不变", blob_count == 2)
    return ev_a, ev_c


# ------------------------------------------------------------ 2. 清理与回收

def test_purge_and_reclaim(ev_a, ev_c):
    print("[2] 到期清理：旧单清除后不再提供证据，无单使用的证据被回收")
    cutoff = datetime(2026, 11, 30, tzinfo=timezone.utc)
    cutoff_ms = int(cutoff.timestamp() * 1000)
    env = {**os.environ, "DB_NAME": "scenario"}
    out = subprocess.run(
        [sys.executable, "-m", "scripts.purge_evidence",
         "--before-date", "2026-11-30", "--batch-size", "1"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("清理脚本退出码为 0", out.returncode == 0, out.stderr)
    result = json.loads(out.stdout)
    check("清除 2 张 cutoff 前的旧单", result.get("purged_runs") == 2, out.stdout)
    check("回收 1 份仅旧单使用的证据 blob", result.get("reclaimed_blobs") == 1, out.stdout)

    check("旧单已不存在", get_run("run-old-1") is None and get_run("run-old-2") is None)
    check("新单保留且证据可读",
          get_run("run-new-1")["evidence"] == ev_c)
    with engine.connect() as conn:
        blob_rows = {row[0] for row in conn.execute(select(blobs.c.checksum))}
        ref_rows = {row[0] for row in conn.execute(select(results.c.run_id))}
    check("无引用的 ev_a blob 已回收", checksum(ev_a) not in blob_rows)
    check("新单引用的 ev_c blob 保留", checksum(ev_c) in blob_rows)
    check("引用表只剩新单", ref_rows == {"run-new-1"})

    # 重跑：作业已完成、动作幂等
    out2 = subprocess.run(
        [sys.executable, "-m", "scripts.purge_evidence",
         "--before-date", "2026-11-30"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("清理可重复执行（already_done）",
          out2.returncode == 0 and json.loads(out2.stdout)["status"] == "already_done",
          out2.stdout + out2.stderr)
    out3 = subprocess.run(
        [sys.executable, "-m", "scripts.purge_evidence", "--reclaim-only"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("回收可单独重复执行", out3.returncode == 0 and
          json.loads(out3.stdout)["reclaimed_blobs"] == 0, out3.stdout + out3.stderr)


# ------------------------------------------------------------ 3. 并发安全

def test_concurrency(ev_a):
    print("[3] 并发：清理最后旧单与新单写入相同证据，新单签发后必读得到")
    # 重建场景：一张旧单独占 blob X，然后并发执行回收与新单签发
    reset_database("scenario")
    metadata.create_all(engine)
    with engine.begin() as conn:
        seed_prerequisites(conn)
        issue_run(conn, "run-old-x", ev_a, now_ms() - 10_000)
    digest_x = checksum(ev_a)

    def worker_reclaim(outcome):
        try:
            with engine.begin() as conn:
                reclaimed, _ = repo.reclaim_orphan_blobs(conn, 50)
                outcome["reclaimed"] = reclaimed
        except Exception as exc:  # 死锁等错误由重试机制兜底
            outcome["error"] = repr(exc)

    def worker_issue(outcome):
        try:
            with engine.begin() as conn:
                conn.execute(runs.insert().values(
                    id="run-new-x", input_id="batch-1", actor="operator@demo.local",
                    status="running", created_at_ms=now_ms(), attempts=1,
                    claim="c2", lease_at_ms=now_ms() + 60_000))
                repo.store_evidence(conn, "run-new-x", ev_a)
                conn.execute(runs.update().where(runs.c.id == "run-new-x").values(
                    status="succeeded", claim=None, lease_at_ms=None))
        except Exception as exc:
            outcome["error"] = repr(exc)

    # 场景 A：先删旧单，再让回收与签发同时抢同一 blob
    with engine.begin() as conn:
        conn.execute(runs.delete().where(runs.c.id == "run-old-x"))
    o1, o2 = {}, {}
    t1 = threading.Thread(target=worker_reclaim, args=(o1,))
    t2 = threading.Thread(target=worker_issue, args=(o2,))
    t1.start(); time.sleep(0.05); t2.start()
    t1.join(timeout=30); t2.join(timeout=30)
    check("两个并发事务都未报错", "error" not in o1 and "error" not in o2, f"{o1} {o2}")
    row = get_run("run-new-x")
    check("新单一签发就立即读得到证据",
          row is not None and row["evidence"] == ev_a and row["checksum"] == digest_x)
    with engine.connect() as conn:
        blob_alive = conn.execute(
            select(blobs.c.checksum).where(blobs.c.checksum == digest_x)).first()
        refs = conn.execute(select(results.c.run_id)).all()
    check("blob 存活且无悬空引用", blob_alive is not None and len(refs) == 1 and refs[0][0] == "run-new-x")

    # 场景 B：blob 仍被引用时，回收绝不删除
    with engine.begin() as conn:
        reclaimed, _ = repo.reclaim_orphan_blobs(conn, 50)
    check("有引用的 blob 不会被回收", reclaimed == 0)


# ------------------------------------------------------------ 4. 旧库迁移

LEGACY_DDL = """
CREATE TABLE users (
  email VARCHAR(160) PRIMARY KEY,
  role VARCHAR(16) NOT NULL,
  password_hash VARCHAR(256) NOT NULL
);
CREATE TABLE input_batches (
  id VARCHAR(36) PRIMARY KEY,
  label VARCHAR(100) NOT NULL,
  owner VARCHAR(160) NOT NULL,
  checksum VARCHAR(64) NOT NULL,
  payload JSON NOT NULL,
  is_demo BOOLEAN NOT NULL,
  created_at_ms BIGINT NOT NULL
);
CREATE TABLE runs (
  id VARCHAR(36) PRIMARY KEY,
  input_id VARCHAR(36) NOT NULL,
  actor VARCHAR(160) NOT NULL,
  status VARCHAR(16) NOT NULL,
  created_at_ms BIGINT NOT NULL,
  finished_at_ms BIGINT,
  attempts INT NOT NULL,
  claim VARCHAR(36),
  lease_at_ms BIGINT,
  error TEXT
);
CREATE TABLE run_evidence (
  run_id VARCHAR(36) PRIMARY KEY,
  checksum VARCHAR(64) NOT NULL,
  evidence JSON NOT NULL
);
CREATE TABLE audit_events (
  id VARCHAR(36) PRIMARY KEY,
  actor VARCHAR(160) NOT NULL,
  action VARCHAR(24) NOT NULL,
  subject VARCHAR(36) NOT NULL,
  created_at_ms BIGINT NOT NULL
);
"""


def test_legacy_migration():
    print("[4] 旧库在线迁移：照常签发回读、分批续跑、重试不重复、迁移后去重")
    reset_database("scenario_legacy")
    legacy_engine = create_engine(
        "mysql+pymysql://scenario:local-scenario-2026@127.0.0.1:13306/scenario_legacy")
    with legacy_engine.begin() as conn:
        for stmt in LEGACY_DDL.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))
        conn.execute(text(
            "INSERT INTO users VALUES "
            "('operator@demo.local','operator','h'),"
            "('admin@demo.local','admin','h')"))
        conn.execute(text(
            "INSERT INTO input_batches VALUES "
            "('batch-1','t','operator@demo.local','x','{}',0,:now)"),
            {"now": now_ms()})
    ev1 = {"trail": [1], "same": True}
    ev2 = json.loads(json.dumps(ev1))  # 与 ev1 内容相同
    ev3 = {"trail": [3], "other": True}
    legacy_rows = [
        ("legacy-1", checksum(ev1), ev1),
        ("legacy-2", checksum(ev2), ev2),
        ("legacy-3", checksum(ev3), ev3),
    ]
    with legacy_engine.begin() as conn:
        for run_id, digest, ev in legacy_rows:
            conn.execute(text(
                "INSERT INTO runs (id,input_id,actor,status,created_at_ms,attempts) "
                "VALUES (:id,'batch-1','operator@demo.local','succeeded',:ts,1)"),
                {"id": run_id, "ts": now_ms()})
            conn.execute(text(
                "INSERT INTO run_evidence (run_id,checksum,evidence) "
                "VALUES (:id,:cs,:ev)"),
                {"id": run_id, "cs": digest, "ev": json.dumps(ev)})

    # 4a. 迁移中途：预备 schema 后手动只迁一批，模拟进程在批次间崩溃
    env = {**os.environ, "DB_NAME": "scenario_legacy"}
    with legacy_engine.begin() as conn:
        repo.ensure_schema(conn)  # 新表与旧表并存，内嵌列放宽为可空
        job = repo.start_job(conn, repo.MIGRATION_JOB)
        moved, more = repo.migrate_legacy_batch(conn, 1)
        repo.progress_job(conn, repo.MIGRATION_JOB, processed=moved)
    check("首批只迁 1 行且报告还有遗留", moved == 1 and more is True)

    # 4b. 迁移窗口内照常签发新单（走 blob 归并路径），并能回读所有单
    test_engine = create_engine(
        "mysql+pymysql://scenario:local-scenario-2026@127.0.0.1:13306/scenario_legacy")
    # 复用 repo 模块（其引用的是默认 engine），改用显式连接执行同等操作
    with test_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO runs (id,input_id,actor,status,created_at_ms,attempts,claim,lease_at_ms) "
            "VALUES ('live-1','batch-1','operator@demo.local','running',:ts,1,'c',:lease)"),
            {"ts": now_ms(), "lease": now_ms() + 60000})
        repo.store_evidence(conn, "live-1", ev3)  # 与 legacy-3 内容相同 → 归并
        conn.execute(text(
            "UPDATE runs SET status='succeeded',claim=NULL,lease_at_ms=NULL WHERE id='live-1'"))
        readable = repo.evidence_for_run(conn, "live-1")
        legacy_still = conn.execute(text(
            "SELECT evidence FROM run_evidence WHERE run_id='legacy-2'")).scalar_one()
    check("迁移窗口内新单签发即归并到既有 blob", readable == ev3)
    check("未迁移旧单仍走旧列回读", json.loads(legacy_still) == ev2)
    # 新签发只写引用，不双写内嵌列（内嵌列应为 SQL NULL）
    with test_engine.connect() as conn:
        live_inline = conn.execute(text(
            "SELECT evidence FROM run_evidence WHERE run_id='live-1'")).scalar_one_or_none()
    check("窗口内新签发不双写内嵌列", live_inline is None, f"got {live_inline!r}")

    # 4c. 续跑迁移至完成（CLI），再带删列重跑
    out = subprocess.run(
        [sys.executable, "-m", "scripts.migrate_evidence", "--batch-size", "1"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("续跑迁移退出码为 0", out.returncode == 0, out.stderr)
    summary = json.loads(out.stdout)
    check("续跑完成状态为 done", summary.get("status") == "done", out.stdout)

    with test_engine.connect() as conn:
        blob_count = conn.execute(select(func.count()).select_from(blobs)).scalar_one()
        ref_count = conn.execute(select(func.count()).select_from(results)).scalar_one()
        inline_left = conn.execute(text(
            "SELECT COUNT(*) FROM run_evidence WHERE evidence IS NOT NULL")).scalar_one()
    check("3 种内容（含重复）只归并出 2 个 blob", blob_count == 2, f"got {blob_count}")
    check("4 张单各有引用（含在线签发的 live-1）", ref_count == 4)
    check("旧内嵌证据已全部清空", inline_left == 0)

    # 4d. 迁移后所有单都能经新路径回读
    with test_engine.begin() as conn:
        for run_id, _, ev in legacy_rows:
            got = repo.evidence_for_run(conn, run_id)
            check(f"旧单 {run_id} 经 blob 路径回读正确", got == ev)
        check("在线新单回读仍正确",
              repo.evidence_for_run(conn, "live-1") == ev3)

    # 4e. 删旧列 + 全流程幂等
    out2 = subprocess.run(
        [sys.executable, "-m", "scripts.migrate_evidence", "--drop-legacy-column"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("删列重跑识别为 already_done", out2.returncode == 0
          and json.loads(out2.stdout)["status"] == "already_done", out2.stdout + out2.stderr)
    out3 = subprocess.run(
        [sys.executable, "-m", "scripts.migrate_evidence", "--drop-column-only"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("旧列被删除", out3.returncode == 0
          and json.loads(out3.stdout)["status"] == "dropped", out3.stdout + out3.stderr)
    with test_engine.connect() as conn:
        cols = {r[0] for r in conn.execute(text("SHOW COLUMNS FROM run_evidence"))}
    check("run_evidence 只剩 run_id 与 checksum", cols == {"run_id", "checksum"}, str(cols))
    # 模拟长连接进程缓存仍认为内嵌列存在：删列后查询应自愈而非抛错
    repo._inline_cache["scenario_legacy"] = True
    with test_engine.connect() as conn:
        healed = repo.legacy_inline_evidence(conn, ["legacy-1"])
    check("删列后陈旧缓存自愈（回退为空）", healed == {})
    check("自愈后陈旧缓存已被清除（下次重新探测）",
          "scenario_legacy" not in repo._inline_cache)
    out4 = subprocess.run(
        [sys.executable, "-m", "scripts.migrate_evidence"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("迁移任意重跑均安全", out4.returncode == 0
          and json.loads(out4.stdout)["status"] == "already_done", out4.stderr)

    # 4f. 迁移后的库也能执行清理与回收
    env2 = {**os.environ, "DB_NAME": "scenario_legacy"}
    out5 = subprocess.run(
        [sys.executable, "-m", "scripts.purge_evidence",
         "--before-date", "2026-12-31", "--batch-size", "2"],
        cwd=BACKEND, env=env2, capture_output=True, text=True)
    check("迁移后清理可执行", out5.returncode == 0, out5.stderr)
    body = json.loads(out5.stdout)
    check("4 张单全部清除、2 个 blob 全部回收",
          body.get("purged_runs") == 4 and body.get("reclaimed_blobs") == 2, out5.stdout)

    legacy_engine.dispose()
    test_engine.dispose()


# ------------------------------------------------------------ 5. 新库无旧列

def test_fresh_deploy():
    print("[5] 全新部署：无旧列时迁移脚本优雅收尾")
    reset_database("scenario_fresh")
    fresh_engine = create_engine(
        "mysql+pymysql://scenario:local-scenario-2026@127.0.0.1:13306/scenario_fresh")
    # 真实部署由启动种子创建账户；这里预置审计外键所需的 admin。
    with fresh_engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS users ("
            "email VARCHAR(160) PRIMARY KEY, role VARCHAR(16) NOT NULL, "
            "password_hash VARCHAR(256) NOT NULL)"))
        conn.execute(text(
            "INSERT INTO users VALUES ('admin@demo.local','admin','h')"))
    env = {**os.environ, "DB_NAME": "scenario_fresh"}
    out = subprocess.run(
        [sys.executable, "-m", "scripts.migrate_evidence"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("退出码为 0 且 migrated=0",
          out.returncode == 0 and json.loads(out.stdout).get("migrated") == 0,
          out.stdout + out.stderr)
    with fresh_engine.connect() as conn:
        cols = {r[0] for r in conn.execute(text("SHOW COLUMNS FROM run_evidence"))}
    check("新库直接是引用结构", cols == {"run_id", "checksum"})
    fresh_engine.dispose()


# ------------------------------------------------------------ 6. 中断续跑与并发压测

def test_interruption_and_stress():
    print("[6] 中断续跑与并发压测：杀进程后续跑、同证据多线程并发签发")
    import signal
    import subprocess

    # 6a. 迁移进程被 kill 后断点续跑
    reset_database("scenario_legacy2")
    leg = create_engine(
        "mysql+pymysql://scenario:local-scenario-2026@127.0.0.1:13306/scenario_legacy2")
    with leg.begin() as conn:
        for stmt in LEGACY_DDL.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))
        conn.execute(text(
            "INSERT INTO users VALUES ('admin@demo.local','admin','h')"))
        conn.execute(text(
            "INSERT INTO input_batches VALUES "
            "('batch-1','t','admin@demo.local','x','{}',0,:now)"),
            {"now": now_ms()})
    contents = [{"v": i % 4} for i in range(40)]  # 40 行、仅 4 种内容
    with leg.begin() as conn:
        for i, ev in enumerate(contents):
            run_id = f"leg-{i:03d}"
            conn.execute(text(
                "INSERT INTO runs (id,input_id,actor,status,created_at_ms,attempts) "
                "VALUES (:id,'batch-1','admin@demo.local','succeeded',:ts,1)"),
                {"id": run_id, "ts": now_ms()})
            conn.execute(text(
                "INSERT INTO run_evidence (run_id,checksum,evidence) "
                "VALUES (:id,:cs,:ev)"),
                {"id": run_id, "cs": checksum(ev), "ev": json.dumps(ev)})

    env = {**os.environ, "DB_NAME": "scenario_legacy2"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "scripts.migrate_evidence", "--batch-size", "1"],
        cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True)
    # 等迁移进行到一半再杀进程
    deadline = time.time() + 30
    processed = 0
    while time.time() < deadline:
        try:
            with leg.connect() as conn:
                row = conn.execute(text(
                    "SELECT processed,state FROM retention_jobs "
                    "WHERE job='evidence_dedup_migration'")).first()
        except Exception:
            row = None  # 首个迁移事务尚未建表
        if row and 0 < row[0] < 39:
            processed = row[0]
            break
        time.sleep(0.05)
    check("迁移进行中被打断", processed > 0, f"processed={processed}")
    proc.send_signal(signal.SIGKILL)
    proc.wait(timeout=10)
    with leg.connect() as conn:
        state = conn.execute(text(
            "SELECT state,processed FROM retention_jobs "
            "WHERE job='evidence_dedup_migration'")).first()
        inline_left = conn.execute(text(
            "SELECT COUNT(*) FROM run_evidence WHERE evidence IS NOT NULL")).scalar_one()
    check("作业留在 running 断点状态", state[0] == "running" and inline_left > 0)

    # 续跑至完成
    out = subprocess.run(
        [sys.executable, "-m", "scripts.migrate_evidence", "--batch-size", "5",
         "--drop-legacy-column"],
        cwd=BACKEND, env=env, capture_output=True, text=True)
    check("续跑成功并删列", out.returncode == 0
          and json.loads(out.stdout)["status"] == "done", out.stderr)
    with leg.connect() as conn:
        blob_count = conn.execute(select(func.count()).select_from(blobs)).scalar_one()
        ref_count = conn.execute(select(func.count()).select_from(results)).scalar_one()
        state = conn.execute(text(
            "SELECT state,processed FROM retention_jobs "
            "WHERE job='evidence_dedup_migration'")).first()
    check("40 行只归并出 4 个 blob（重试未重复存储）", blob_count == 4, f"got {blob_count}")
    check("40 张单引用齐全", ref_count == 40)
    check("台账记录处理 40 行且状态 done", state[1] == 40 and state[0] == "done")
    leg.dispose()

    # 6b. 多线程并发签发相同证据 + 并发回收
    reset_database("scenario_stress")
    stress_engine = create_engine(
        "mysql+pymysql://scenario:local-scenario-2026@127.0.0.1:13306/scenario_stress")
    with stress_engine.begin() as conn:
        metadata.create_all(conn)
        conn.execute(users.insert().values(
            email="admin@demo.local", role="admin", password_hash="h"))
        conn.execute(inputs.insert().values(
            id="batch-1", label="t", owner="admin@demo.local",
            checksum="x", payload={"actions": []}, is_demo=False, created_at_ms=now_ms()))

    shared_ev = {"shared": "evidence", "n": 7}
    errors = []

    def issuer(k):
        try:
            for j in range(12):
                with stress_engine.begin() as conn:
                    rid = f"stress-{k}-{j}"
                    conn.execute(runs.insert().values(
                        id=rid, input_id="batch-1", actor="admin@demo.local",
                        status="running", created_at_ms=now_ms(), attempts=1,
                        claim=f"c-{rid}", lease_at_ms=now_ms() + 60_000))
                    repo.store_evidence(conn, rid, shared_ev)
                    conn.execute(runs.update().where(runs.c.id == rid).values(
                        status="succeeded", claim=None, lease_at_ms=None))
        except Exception as exc:
            errors.append(repr(exc))

    def reclaimer():
        try:
            for _ in range(15):
                with stress_engine.begin() as conn:
                    repo.reclaim_orphan_blobs(conn, 10)
        except Exception as exc:
            errors.append(repr(exc))

    threads = [threading.Thread(target=issuer, args=(k,)) for k in range(5)]
    threads += [threading.Thread(target=reclaimer) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    check("并发签发/回收无异常（含死锁重试场景）", not errors, str(errors[:3]))
    with stress_engine.connect() as conn:
        blob_count = conn.execute(select(func.count()).select_from(blobs)).scalar_one()
        ref_count = conn.execute(select(func.count()).select_from(results)).scalar_one()
        run_count = conn.execute(select(func.count()).select_from(runs)).scalar_one()
        # 无悬空引用：每个引用都能 join 到 blob
        joined = conn.execute(select(func.count()).select_from(
            results.join(blobs, results.c.checksum == blobs.c.checksum))).scalar_one()
    check("60 张并发单全部签发且证据可读", run_count == 60 and ref_count == 60)
    check("相同证据只存 1 个 blob", blob_count == 1, f"got {blob_count}")
    check("不存在悬空引用", joined == ref_count)
    stress_engine.dispose()


if __name__ == "__main__":
    ev_a, ev_c = test_new_schema()
    test_purge_and_reclaim(ev_a, ev_c)
    test_concurrency(ev_a)
    test_legacy_migration()
    test_fresh_deploy()
    test_interruption_and_stress()
    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    sys.exit(1 if FAIL else 0)
