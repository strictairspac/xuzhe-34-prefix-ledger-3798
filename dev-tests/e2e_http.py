"""真实 FastAPI + worker 的 HTTP 端到端验证。"""
import json
import urllib.request

BASE = "http://127.0.0.1:18000"
PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name} {detail}")


def call(method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode())


def login(email):
    _, body = call("POST", "/api/auth/login",
                   body={"email": email, "password": "Xuzhe-lab-2026"})
    return body["access_token"]


def wait_run(run_id, token):
    for _ in range(60):
        _, run = call("GET", f"/api/runs/{run_id}", token)
        if run["status"] in ("succeeded", "failed"):
            return run
        import time
        time.sleep(0.5)
    raise RuntimeError("run 未在时限内结束")


print("[E2E] 登录、提交批次、worker 签发证据")
token = login("operator@demo.local")
check("操作员登录拿到 JWT", bool(token))

with open("/workspace/backend/src/domain/fixtures.py", encoding="utf-8") as f:
    pass  # 仅确认演示数据来源存在

# 相同内容的批次提交两次，制造相同证据
payload = {
    "label": "e2e 归并验证",
    "data": {"actions": [
        {"action": "stock", "sample": {"code": "MUSK", "bin_slot": "R-02", "grams": 20}},
        {"action": "lookup", "prefix": "MU", "limit": 10},
    ]},
}
_, batch1 = call("POST", "/api/batches", token, payload)
_, batch2 = call("POST", "/api/batches", token, dict(payload, label="e2e 归并验证-副本"))
_, run1 = call("POST", "/api/runs", token, {"input_id": batch1["id"]})
_, run2 = call("POST", "/api/runs", token, {"input_id": batch2["id"]})
r1 = wait_run(run1["id"], token)
r2 = wait_run(run2["id"], token)
check("两张单均执行成功",
      r1["status"] == r2["status"] == "succeeded", f"{r1['status']} {r2['status']}")
check("相同业务输入产生相同校验值",
      r1["checksum"] and r1["checksum"] == r2["checksum"],
      f"{r1['checksum']} vs {r2['checksum']}")
check("详情接口回读到证据内容",
      r1["evidence"] is not None and r1["evidence"]["matches_mysql"] is True)
check("原单号各自保留", r1["id"] != r2["id"])

# 底层只存一份 blob
import pymysql
conn = pymysql.connect(host="127.0.0.1", port=13306, user="scenario",
                       password="local-scenario-2026", database="scenario")
with conn.cursor() as cur:
    cur.execute("SELECT COUNT(*) FROM evidence_blobs WHERE checksum=%s", (r1["checksum"],))
    blob_rows = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM run_evidence WHERE checksum=%s", (r1["checksum"],))
    ref_rows = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM run_evidence")
    all_refs = cur.fetchone()[0]
conn.close()
check("内容寻址 blob 只存一份", blob_rows == 1, f"got {blob_rows}")
check("两张单各有引用", ref_rows == 2, f"got {ref_rows}")
check("引用表即两张新单（演示种子不产生 run）", all_refs == 2, f"got {all_refs}")

# 导出可下载且内容自洽
status, exported = call("GET", f"/api/runs/{r1['id']}/export", token)
check("导出返回 200 且 checksum 自洽",
      status == 200 and exported["checksum"] == r1["checksum"]
      and exported["run_id"] == r1["id"] and "evidence" in exported)

# viewer 也能下载；失败单/不存在单的行为保持不变
viewer = login("viewer@demo.local")
status2, _ = call("GET", f"/api/runs/{r1['id']}/export", viewer)
check("viewer 可下载已完成证据", status2 == 200)
try:
    call("POST", "/api/runs", viewer, {"input_id": batch1["id"]})
    check("viewer 不能提交任务", False)
except urllib.error.HTTPError as exc:
    check("viewer 不能提交任务", exc.code == 403)

print(f"\nE2E 结果：{PASS} 通过 / {FAIL} 失败")
raise SystemExit(1 if FAIL else 0)
