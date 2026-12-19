# ADR-001 模块化单体：保留 FastAPI + SQLAlchemy + SQLite

- 状态：已采纳（2026-12-19）

## 背景

现有 AccuCount 为单进程 FastAPI 应用，SQLite（WAL）+ SQLAlchemy 2.0，前端 React 18 / AntD 5。需要扩展进销存与制造。ERPNext 基于 Frappe 框架（DocType、Hook、Redis、MariaDB、Node 构建链），部署与运维成本高，且为 GPL-3.0。

## 决策

1. 保持在现有技术栈内做**模块化单体**：新增 `routers/` 与领域引擎模块（`inventory.py` 等），不引入 Frappe 运行时，不复制 ERPNext 源代码。
2. 后续把 `api.py`（3200 行）按域拆分为 `routers/*`，共用 `api_access_guard`、`AppError` 约定与同一数据库事务。
3. 数据库访问只用 SQLAlchemy ORM/可移植类型；SQLite 为默认，生产量级上升时可切换 PostgreSQL。

## 备选方案

| 方案 | 放弃原因 |
|---|---|
| 直接把 AccuCount 作为模块塞进 ERPNext / Frappe | 技术栈割裂、GPL 传染、既有账簿与税务引擎需重写，失去「保留中国记账方式」 |
| 新建微服务 | 单公司账套数据量小，分布式事务与运维成本不划算 |
| 重写为新框架 | 现有 5800 行后端 + 8100 行前端已覆盖总账/税务/资产，重写风险高 |

## 后果

- 正向：改动集中在新增模块；旧账套经 `migrate.ADD_COLUMNS` 幂等升级；一张数据库事务保证「单据 + 流水 + 凭证」原子性。
- 负向：单进程并发有限，SQLite 写锁串行；高并发多租户场景需要演进到 PostgreSQL 与连接池。