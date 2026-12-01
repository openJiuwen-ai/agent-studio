-- Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
-- Issue #1475 超长上下文压缩与摘要：数据库增量
-- 依据：超长上下文压缩方案.md §3.3 / §5.2
-- 所有变更向后兼容：t_agent 新增可空列，老数据无值时运行时按压缩关闭处理。
-- 全新安装无需执行本脚本：ddl.sql / ddl_postgres.sql 的建表语句已包含该列。
-- 注意：ADD COLUMN 不幂等。若目标库已存在该列（例如早期按 VARCHAR(2048) 手工加过），
--      请跳过 ADD COLUMN，仅按需执行下方 MODIFY 对齐列类型，避免超长自定义摘要提示词被截断。

-- 1. MySQL
ALTER TABLE t_agent
    ADD COLUMN context_compression MEDIUMTEXT NULL COMMENT '超长上下文压缩配置(JSON: enable/tokensThreshold/messagesThreshold/messagesToKeep/keepLastRound/compressionTargetTokens/toolResultTokensThreshold/enableRecall/summaryPrompt)';
-- 列已存在时改为：
-- ALTER TABLE t_agent MODIFY COLUMN context_compression MEDIUMTEXT NULL COMMENT '超长上下文压缩配置(JSON)';

-- 2. PostgreSQL
ALTER TABLE t_agent
    ADD COLUMN context_compression TEXT NULL;
COMMENT ON COLUMN t_agent.context_compression IS '超长上下文压缩配置(JSON)';
-- PostgreSQL 可用 IF NOT EXISTS 做到幂等：ADD COLUMN IF NOT EXISTS context_compression TEXT NULL;
