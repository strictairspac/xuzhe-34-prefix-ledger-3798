# 无梗香料房·香料配伍代号前缀寻样

基础设施 / 数据库 · 压缩基数树前缀寻址与边分裂合并 · 小型纯后端服务

无梗香料房的 7 人留样组收录配伍试样，调香台在复调前只拿到一段批内代号。旧流程逐行搜代号，容易把下划线当通配符、漏取恰好等于前缀的母样、让退库试样继续显示在领样清单里。结果随调香台领样交接单导出。

## 模块

1. 试样入架登记
2. 退样与索引回收
3. 压缩前缀寻样
4. 调香台领样交接

## 核心机制

压缩基数树存放非空边段和子树条数，新增在最长共同前缀处分裂边，撤销时移除空叶并压缩单子分支。查询支持落在边段内部，先读子树条数，再按代号顺序枚举限定数量的候选。每一步与 MySQL 临时表的一致性对照，寻样使用字面量前缀 LIKE。

限定 ASCII 大写代号、单批最多 150 条操作；真实配方和外部库存系统不在接入范围。

## 启动

```bash
cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T backend python -m scripts.seed_demo
```

API 网关 `http://127.0.0.1:18273`。直接后端端口为 `19273`，数据库端口为 `17773`。
查看 `/health`、`/api/profile` 和 `/openapi.json`。各端口默认仅监听本地回环地址。

| 服务 | 职责 |
|---|---|
| gateway | NGINX API 反向代理 |
| backend | Python 3.11、FastAPI、Pydantic、SQLAlchemy |
| worker | SQL 持久队列、业务执行和运行证据 |
| db | MySQL 8.0 / 输入、任务、证据和审计 |
| redis | Worker 心跳与依赖健康 |

## 演示权限

三个账户共用本地演示密码 `Xuzhe-lab-2026`。关闭 `SEED_DEMO` 后启动时跳过演示种子。
如需接入其他客户端，使用实际配置覆盖示例签名密钥及数据库口令。

| 账户 | 能力 |
|---|---|
| `viewer@demo.local` | 读取输入、任务和下载已完成证据 |
| `operator@demo.local` | 读取并提交输入和执行任务 |
| `admin@demo.local` | 以上权限及读取审计记录 |

## 业务交班剧本

1. 访问 `http://127.0.0.1:18273/health`，确认数据库与 worker 就绪。
2. POST `/api/auth/login` 取得操作员 JWT。随后的鉴权请求使用 `Authorization: Bearer <access_token>`。
3. GET `/api/batches` 获取交班样本 ID，再 GET `/api/batches/{id}` 读取输入和校验和。
4. POST `/api/batches` 保存这次交班快照，请求示例如下。
5. POST `/api/runs` 携带 `{"input_id":"<新批次 ID>"}` 创建后台执行。
6. GET `/api/runs/{id}` 直到状态为 `succeeded`。查看 MU 前缀计数和分页，检查下划线前缀仅匹配 MUSK_BASE，撤销 MUSK-BETA 后复核树边重合并。
7. GET `/api/runs/{id}/export` 下载 JSON。管理员可以从 `/api/audit` 查到创建、排队和完成记录。

```json
{
  "label": "交班验证",
  "data": {
    "actions": [
      {
        "action": "stock",
        "sample": {
          "code": "MUSK",
          "bin_slot": "R-02",
          "grams": 20
        }
      },
      {
        "action": "stock",
        "sample": {
          "code": "MUSK-BETA",
          "bin_slot": "R-04",
          "grams": 13
        }
      },
      {
        "action": "stock",
        "sample": {
          "code": "MUSK-BASE",
          "bin_slot": "R-05",
          "grams": 28
        }
      },
      {
        "action": "stock",
        "sample": {
          "code": "MUSK_BASE",
          "bin_slot": "R-09",
          "grams": 12
        }
      },
      {
        "action": "lookup",
        "prefix": "MU",
        "limit": 2
      },
      {
        "action": "lookup",
        "prefix": "MUSK-B",
        "limit": 10
      },
      {
        "action": "lookup",
        "prefix": "MUSK_",
        "limit": 10
      },
      {
        "action": "retire",
        "code": "MUSK-BETA"
      },
      {
        "action": "lookup",
        "prefix": "MUSK-BA",
        "limit": 10
      },
      {
        "action": "retire",
        "code": "MUSK-BETA"
      },
      {
        "action": "stock",
        "sample": {
          "code": "MUSK",
          "bin_slot": "R-99",
          "grams": 15
        }
      },
      {
        "action": "lookup",
        "prefix": "MUSK",
        "limit": 10
      }
    ]
  }
}
```

## 目录与配置

- `backend/src/domain/` 包含业务规格、输入、样本和机制实现。
- `backend/src/routes/`、`services/`、`repositories/` 对应接口、执行和存取。
- `backend/src/models.py` 定义用户、批次、任务、运行证据与审计表。
- `backend/src/constants.py` 和 OpenAPI 定义角色与运行状态。任务状态依次为 queued、running、succeeded 或 failed。
- `.env.example` 包含回环端口、数据库驱动、Redis 地址、JWT 与 seed 配置。
- 开发时可以用 `docker compose up -d --build backend worker` 单独迭代 Python 服务。BI 或其他下游可读取导出的 JSON。
- 停止并清除本次演示数据使用 `docker compose down -v --remove-orphans`。

## 许可证

本批项目使用 MIT License，见 LICENSE。
