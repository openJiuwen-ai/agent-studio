-- Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
-- Issue #1475 超长上下文压缩与摘要：数据库增量（PostgreSQL）
-- 依据：超长上下文压缩方案.md §3.3 / §5.2
-- 所有变更向后兼容：t_agent 新增可空列，老数据无值时运行时按压缩关闭处理。
-- 全新安装无需执行本脚本：ddl_postgres.sql 的建表语句已包含该列。
-- MySQL 请使用同目录的 issue-1475-context-compression.sql。

ALTER TABLE t_agent
    ADD COLUMN IF NOT EXISTS context_compression TEXT NULL;
COMMENT ON COLUMN t_agent.context_compression IS '超长上下文压缩配置(JSON)';
