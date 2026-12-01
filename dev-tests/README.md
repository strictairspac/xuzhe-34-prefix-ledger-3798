# 证据归并 / 迁移 / 清理的验证脚本

这些脚本依赖本机独立的 MariaDB 与 Redis（**不是** docker-compose 里的服务），
连接信息通过环境变量覆盖，默认指向 `127.0.0.1:13306`：

```bash
# 一次性准备本地 MariaDB（示例）
mariadb-install-db --datadir=/tmp/mysql-data --skip-test-db
mariadbd --datadir=/tmp/mysql-data --socket=/tmp/mysql-run/mysqld.sock \
  --port=13306 --bind-address=127.0.0.1
mysql -u root -e "CREATE DATABASE scenario CHARACTER SET utf8mb4;
  CREATE USER 'scenario'@'%' IDENTIFIED BY 'local-scenario-2026';
  GRANT ALL PRIVILEGES ON *.* TO 'scenario'@'%'; FLUSH PRIVILEGES;"
redis-server --port 16379 --bind 127.0.0.1 --save ""
```

## test_evidence_lifecycle.py

仓储层端到端集成测试（56 项断言），使用 `python -I` 隔离运行，覆盖：

1. 新结构：相同证据归并一份 blob、各单保留原单号与校验值、签发即可读
2. 到期清理：旧单 404、无引用 blob 回收、动作可重复执行
3. 并发：回收与新单同时写相同证据，无悬空引用且新单立即可读
4. 旧库在线迁移：迁移窗口照常签发回读、SIGKILL 后续跑、重试不重复存储
5. 全新部署：无旧列时迁移脚本优雅收尾
6. 中断续跑与 5 线程并发签发 + 2 线程并发回收压测

```bash
python -I test_evidence_lifecycle.py
```

## e2e_http.py

真实 FastAPI + worker 的 HTTP 端到端验证（11 项断言）。先在 `/workspace/backend`
启动 uvicorn（端口 18000）与 worker，再运行：

```bash
python -I e2e_http.py
```
