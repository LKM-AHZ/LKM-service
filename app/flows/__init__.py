"""Prefect flows 定义 + 跨域纯体层（M5 7.2.5，蓝图《后端规划.md》§八 `flows/`）。

本包合并了两层（原 ``app/flows/`` 与 ``core/flows/``）：

**1. Prefect flow 编排**（``analytics`` / ``cron`` / ``feed_backfill`` / ``ops_daily`` /
``search_reindex`` / ``user_dim``）

Prefect deployment 负责 cron 触发（cron.* 经总线）及复杂数据管道的 DAG / 失败重试 /
回填由本层 Prefect flow 编排。flow 不复制业务 SQL，只复用各域 owner 侧既有入口。

**2. 跨域纯体层**（``analytics_body`` / ``ops_daily_body`` / ``feed_backfill_body`` /
``search_reindex_body``）

被 Prefect flow 与 worker cron 回落路径共用，**不 import Prefect**——纯函数体，故
worker 在未装 Prefect 的环境也能直调。
"""
