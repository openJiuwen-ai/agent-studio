# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from enum import Enum
from typing import Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from common_utils.crypto_tool import decrypt


def _decrypt(v):
    """通用解密验证器：尝试解密，失败则返回原文（明文兼容）。"""
    return decrypt(v)


class ServerSettings(BaseSettings):
    host: str = Field(default="127.0.0.1", validation_alias="SERVER_HOST")
    port: int = Field(default=8000, validation_alias="SERVER_PORT")
    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")
    # HTTPS 配置（参考 agentBuilder-engine）
    https: bool = Field(default=False, validation_alias="HTTPS")
    tls_cert_path: str = Field(default="", validation_alias="TLS_CERT_PATH")
    tls_key_path: str = Field(default="", validation_alias="TLS_CERT_KEY_PATH")
    tls_key_password: str = Field(default="", validation_alias="TLS_CERT_KEY_PASSWD")
    tls_ciphers: str = Field(default="TLSv1.2 TLSv1.3", validation_alias="TLS_CIPHERS")
    # Uvicorn worker 数量，未设置时默认 1
    workers: int = Field(default=1, validation_alias="GUNICORN_WORK_NUM")
    # Nginx 负载均衡模式。启用时 uvicorn 以单 worker 运行，由 Nginx 做负载均衡
    nginx_load_balancing: bool = Field(default=False, validation_alias="NGINX_LOAD_BALANCING")
    docs_enabled: bool = Field(default=False, validation_alias="API_DOCS_ENABLED")
    # 性能日志开关，默认开启。设为 false 关闭 performance_logger 输出
    performance_log_enabled: bool = Field(default=True, validation_alias="PERFORMANCE_LOG_ENABLED")
    # 性能日志级别，默认 WARNING (静默)；设为 INFO 才真正打印 perf 指标
    performance_log_level: str = Field(default="WARNING", validation_alias="PERFORMANCE_LOG_LEVEL")

    @field_validator("performance_log_level", mode="before")
    @classmethod
    def _perf_level_default(cls, v):
        """空字符串按默认 WARNING 处理。"""
        return v or "WARNING"

    @field_validator("nginx_load_balancing", mode="before")
    @classmethod
    def _empty_str_to_false(cls, v):
        """K8s YAML 中空字符串 value: '' 会导致 bool 解析失败，需转为 False。"""
        if v == "" or v is None:
            return False
        return v

    @field_validator("docs_enabled", mode="before")
    @classmethod
    def _docs_empty_str_to_false(cls, v):
        """兼容 K8s/Docker Compose 中空字符串值。"""
        if v == "" or v is None:
            return False
        return v

    @field_validator("performance_log_enabled", mode="before")
    @classmethod
    def _empty_str_to_true(cls, v):
        """K8s YAML 中空字符串 value: '' 会导致 bool 解析失败，需转为默认值 True。"""
        if v == "" or v is None:
            return True
        return v

    @field_validator("workers", mode="before")
    @classmethod
    def _empty_str_to_default(cls, v):
        """兼容已有配置中的空字符串，并按默认值 1 处理。"""
        if v == "":
            return 1
        return v

    @field_validator("workers")
    @classmethod
    def _validate_workers(cls, v: int) -> int:
        if v < 1:
            raise ValueError("GUNICORN_WORK_NUM must be >= 1")
        return v

    @field_validator("tls_key_password", mode="after")
    @classmethod
    def _decrypt_tls_key_password(cls, v):
        return _decrypt(v)


class ModelConfigStrategyType(str, Enum):
    """模型配置来源策略"""
    ENV = "env"
    IR = "ir"
    OBS = "obs"


class LLMSettings(BaseSettings):
    api_key: str = Field(default="sk-placeholder", validation_alias="IR_LLM_API_KEY")
    api_base: str = Field(default="", validation_alias="MODEL_ROUTER_API")
    ssl_verify: bool = Field(default=False, validation_alias="IR_LLM_SSL_VERIFY")
    # LLM 调用读取超时（秒），与原版 agentBuilder-engine 的 STREAM_READ_TIMEOUT 保持一致
    timeout: float = Field(default=900.0, validation_alias="STREAM_READ_TIMEOUT")
    # 流式首 chunk 超时（秒），透传给 openjiuwen ModelClientConfig.stream_first_chunk_timeout。
    # 默认与 agent-core 一致（300s）；0 = 关闭该层超时（None）。
    stream_first_chunk_timeout: Optional[float] = Field(
        default=300.0, validation_alias="STREAM_FIRST_CHUNK_TIMEOUT"
    )
    # 流式 chunk 间隔超时（秒），透传给 openjiuwen ModelClientConfig.stream_idle_timeout。
    # agent-core 默认 60s 对长思考（thinking）/ 网关攒批等场景偏严，这里放宽到 300s；
    # 0 = 关闭该层超时（None）。须保持 <= timeout（STREAM_READ_TIMEOUT）。
    stream_idle_timeout: Optional[float] = Field(
        default=300.0, validation_alias="STREAM_IDLE_TIMEOUT"
    )

    # Model configuration defaults
    model_name: str = Field(default="", validation_alias="IR_LLM_MODEL_NAME")
    temperature: float = Field(default=0.5, validation_alias="IR_LLM_TEMPERATURE")
    top_p: float = Field(default=0.5, validation_alias="IR_LLM_TOP_P")
    max_tokens: int = Field(default=4096, validation_alias="IR_LLM_MAX_TOKENS")

    # 模型配置来源策略: env / ir / obs（默认 obs：OBS 直连，绕过模型路由）
    model_config_strategy: ModelConfigStrategyType = Field(
        default=ModelConfigStrategyType.OBS, validation_alias="MODEL_CONFIG_STRATEGY"
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        protected_namespaces=("settings_",),
    )

    @field_validator("api_key", mode="after")
    @classmethod
    def _decrypt_api_key(cls, v):
        return _decrypt(v)

    @field_validator("stream_first_chunk_timeout", "stream_idle_timeout", mode="before")
    @classmethod
    def _normalize_stream_timeout(cls, v, info):
        """流式超时归一：空串按默认值；0 关闭该层超时（None）；负数直接报错。

        openjiuwen 的 ModelClientConfig 对这两个字段要求 gt=0，负值若漏到这里会在
        首次建模时才炸，故在配置加载期就拦住；0 是显式的"关闭"语义。
        """
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return cls.model_fields[info.field_name].default
            v = float(v)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if v < 0:
                raise ValueError(
                    f"{info.field_name} must be >= 0 (0 disables the timeout), got {v}"
                )
            if v == 0:
                return None
        return v


class ObjectStorageSettings(BaseSettings):
    type: str = Field(default="OBS", validation_alias="STORAGE_TYPE")
    custom_module: str = Field(default="", validation_alias="STORAGE_CUSTOM_MODULE")
    custom_class: str = Field(default="", validation_alias="STORAGE_CUSTOM_CLASS")
    server: str = Field(default="", validation_alias="DATASOURCE_OBS_SERVER")
    bucket: str = Field(default="", validation_alias="DATASOURCE_OBS_BUCKET")
    access_key: str = Field(default="", validation_alias="DATASOURCE_OBS_AK")
    secret_key: str = Field(default="", validation_alias="DATASOURCE_OBS_SK")
    enable_ssl: bool = Field(
        default=False, validation_alias="DATASOURCE_OBS_ENABLE_SSL"
    )
    path_style: Literal["path", "virtual"] = Field(
        default="path", validation_alias="DATASOURCE_OBS_PATH_STYLE"
    )
    local_base_path: str = Field(
        default="", validation_alias="STORAGE_LOCAL_BASE_PATH"
    )
    local_bucket: str = Field(
        default="", validation_alias="STORAGE_LOCAL_BUCKET"
    )
    staging_bucket: str = Field(
        default="agent-builder-files-staging", validation_alias="OBS_STAGING_BUCKET"
    )
    expire_time: int = Field(default=7, validation_alias="OBS_EXPIRE_TIME")
    max_resolve_size: int = Field(
        default=5000, validation_alias="AGENT_MAX_RESOLVE_SIZE"
    )
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @field_validator("secret_key", mode="after")
    @classmethod
    def _decrypt_keys(cls, v):
        return _decrypt(v)


class HealthCheckSettings(BaseSettings):
    """健康检查配置。"""

    custom_rsp: str = Field(default="", validation_alias="CUSTOM_HEALTH_CHECK_RSP")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class SecuritySandboxSettings(BaseSettings):
    """Security sandbox configuration for code execution."""

    server: str = Field(default="", validation_alias="SECURITY_SANDBOX_SERVER")
    ssl_verify: bool = Field(
        default=False, validation_alias="SECURITY_SANDBOX_SSL_VERIFY"
    )
    idle_ttl_seconds: int = Field(
        default=600, validation_alias="SECURITY_SANDBOX_IDLE_TTL"
    )
    # 沙箱内层超时：与代码节点异常处理外层超时（exceptionProcess.timeout）取小生效；
    # 节点级配置值大于此处时会被沙箱在本值处截断，需联动调大本值才可生效
    timeout_seconds: int = Field(
        default=900, validation_alias="SECURITY_SANDBOX_TIMEOUT"
    )
    sandbox_type: str = Field(
        default="aio", validation_alias="SECURITY_SANDBOX_TYPE"
    )
    scope: str = Field(default="system", validation_alias="SECURITY_SANDBOX_SCOPE")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class WorkflowLogSettings(BaseSettings):
    """Workflow logger configuration."""

    level: str = Field(default="WARNING", validation_alias="WORKFLOW_LOG_LEVEL")
    graph_level: str = Field(default="WARNING", validation_alias="GRAPH_LOG_LEVEL")
    llm_level: str = Field(default="WARNING", validation_alias="LLM_LOG_LEVEL")
    # 性能埋点级别（workflow_cache|hit/miss、ir_convert|、agent_group_stream| 等）。
    # 缺省 WARNING 保持静默；排查性能问题时设为 INFO 打开埋点。
    performance_level: str = Field(
        default="WARNING", validation_alias="PERFORMANCE_LOG_LEVEL"
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class LlmCallLoggingSettings(BaseSettings):
    """Model call logging configuration.

    Controls whether the model-call detail callbacks (request/response/usage/
    latency/tool_calls) are registered. Error callback is always registered
    regardless of this switch. Defaults to off; set MODEL_CALL_LOGGING_ENABLED=true
    to enable detail logging (still subject to the WORKFLOW_LOG_LEVEL <= INFO gate).
    """

    enabled: bool = Field(default=False, validation_alias="MODEL_CALL_LOGGING_ENABLED")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class OtelSettings(BaseSettings):
    """OpenTelemetry tracer configuration.

    All fields are optional with sensible defaults. Set ``OTEL_ENABLED=true``
    and ``OTEL_EXPORTER_ENDPOINT`` to activate OTel span export.
    """

    enabled: bool = Field(default=False, validation_alias="OTEL_ENABLED")
    exporter_type: str = Field(default="console", validation_alias="OTEL_EXPORTER_TYPE")
    exporter_endpoint: str = Field(default="", validation_alias="OTEL_EXPORTER_ENDPOINT")
    protocol: str = Field(default="grpc", validation_alias="OTEL_PROTOCOL")
    headers: dict[str, str] = Field(default_factory=dict, validation_alias="OTEL_HEADERS")
    service_name: str = Field(
        default="agent-runtime", validation_alias="OTEL_SERVICE_NAME"
    )
    service_version: str = Field(default="", validation_alias="OTEL_SERVICE_VERSION")
    sample_rate: float = Field(default=1.0, validation_alias="OTEL_SAMPLE_RATE")
    schedule_delay_millis: int = Field(
        default=5000, validation_alias="OTEL_SCHEDULE_DELAY_MILLIS"
    )

    @field_validator("sample_rate", mode="after")
    @classmethod
    def _validate_sample_rate(cls, v) -> float:
        """保证有限且落在 [0, 1]；nan/inf 回退默认 1.0，避免 TraceIdRatioBased 抛错。"""
        import math

        try:
            rate = float(v)
        except (TypeError, ValueError):
            return 1.0
        if not math.isfinite(rate):
            return 1.0
        if rate < 0.0:
            return 0.0
        if rate > 1.0:
            return 1.0
        return rate
    export_timeout_ms: int = Field(default=30000, validation_alias="OTEL_EXPORT_TIMEOUT_MS")
    max_export_batch_size: int = Field(
        default=512, validation_alias="OTEL_MAX_EXPORT_BATCH_SIZE"
    )
    redaction_enabled: bool = Field(
        default=True, validation_alias="OTEL_REDACTION_ENABLED"
    )
    redact_prompts: Optional[bool] = Field(
        default=None, validation_alias="OTEL_REDACT_PROMPTS"
    )
    redact_completions: Optional[bool] = Field(
        default=None, validation_alias="OTEL_REDACT_COMPLETIONS"
    )
    max_attr_length: int = Field(default=4096, validation_alias="OTEL_MAX_ATTR_LENGTH")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class CacheSettings(BaseSettings):
    """多级缓存配置（L1 内存 LRU + L2 Redis）。"""

    max_ir_cache_num: int = Field(default=100, validation_alias="MAX_IR_CACHE_NUM")
    max_workflow_cache_num: int = Field(
        default=100, validation_alias="MAX_WORKFLOW_CACHE_NUM"
    )
    max_agent_cache_num: int = Field(
        default=100, validation_alias="MAX_AGENT_CACHE_NUM"
    )
    max_agent_group_cache_num: int = Field(
        default=100, validation_alias="MAX_AGENT_GROUP_CACHE_NUM"
    )
    max_intent_rule_cache_num: int = Field(
        default=100, validation_alias="MAX_AGENT_RULE_CACHE_NUM"
    )
    cache_ttl_seconds: int = Field(default=3600, validation_alias="CACHE_TTL_SECONDS")
    mem_cache_ttl_seconds: int = Field(
        default=3600, validation_alias="MEM_CACHE_TTL_SECONDS"
    )
    # 构建期子 IR 并发预取的单批并发上限（async_ir_load_batch）。
    # 必须 ≥1：0 会使信号量 acquire 永久阻塞（请求挂起无报错），ge=1
    # 让非法 env 在启动期即 ValidationError fail-fast。
    # 注意：这是"每次批量调用"的约束而非全局预算——冷缓存下瞬时 Redis 连接
    # 需求 ≈ 并发构建请求数 × 本值，需与 REDIS_MAX_CONNECTIONS（共享池，
    # 默认 50）核算：默认 5 时约 10 个并发冷构建才会触顶（上限 10 时约
    # 5 个即触顶）；redis-py 池耗尽抛 "Too many connections" 不排队。
    ir_load_max_concurrency: int = Field(
        default=5, ge=1, validation_alias="IR_LOAD_MAX_CONCURRENCY"
    )
    ir_cache_ttl_seconds: int = Field(
        default=24 * 60 * 60, validation_alias="IR_CACHE_TTL_SECONDS", ge=1
    )
    workflow_cache_ttl_seconds: int = Field(
        default=24 * 60 * 60, validation_alias="WORKFLOW_CACHE_TTL_SECONDS", ge=1
    )
    # Workflow 实例复用（issue #1555）：恒为静态图复用（引擎 reentrant compile
    # + Patch B + LazyWorkflow 保留制缓存）；能力探测失败时进程级自动降级为直建。
    # 注意与 MAX_WORKFLOW_CACHE_NUM 区分：后者是 BPMN spec 缓存队列（jiuwen
    # orchestration 路径）的容量，本配置是 openjiuwen Workflow 实例缓存的容量。
    workflow_instance_cache_num: int = Field(
        default=100, ge=1, validation_alias="WORKFLOW_INSTANCE_CACHE_NUM"
    )
    agent_cache_ttl_seconds: int = Field(
        default=24 * 60 * 60, validation_alias="AGENT_CACHE_TTL_SECONDS", ge=1
    )
    max_cache_data_size: int = Field(
        default=2 * 1024 * 1024, validation_alias="MAX_CACHE_DATA_SIZE"
    )
    ir_cache_enable: bool = Field(default=True, validation_alias="IR_CACHE_ENABLE")
    max_model_service_cache_num: int = Field(
        default=500, validation_alias="MAX_MODEL_SERVICE_CACHE_NUM"
    )
    max_model_auth_cache_num: int = Field(
        default=500, validation_alias="MAX_MODEL_AUTH_CACHE_NUM"
    )
    model_cache_mem_ttl: int = Field(
        default=60, validation_alias="MODEL_CACHE_MEM_TTL"
    )
    model_cache_redis_ttl: int = Field(
        default=300, validation_alias="MODEL_CACHE_REDIS_TTL"
    )
    kb_config_cache_ttl: int = Field(
        default=300, validation_alias="KB_CONFIG_CACHE_TTL"
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class SkillStorageSettings(BaseSettings):
    """Skill 文件存储路径配置。

    生产环境：work_dir（如 /opt/tmp/agent）由 Dockerfile 预创建，路径已存在，不需要此变量。
    开发环境：本地不存在容器路径，通过 SKILL_STORAGE_DIR 环境变量指定本地存储目录。
    """

    skill_storage_dir: str = Field(
        default="/opt/tmp/agent", validation_alias="SKILL_STORAGE_DIR"
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class OpenSearchSettings(BaseSettings):
    """OpenSearch connection settings for memory library."""

    hosts: str = Field(default="localhost:9200", validation_alias="OPENSEARCH_HOSTS")
    use_ssl: Optional[bool] = Field(default=None, validation_alias="OPENSEARCH_USE_SSL")
    ssl_verify: bool = Field(default=False, validation_alias="OPENSEARCH_SSL_VERIFY")
    username: str = Field(default="admin", validation_alias="OPENSEARCH_USERNAME")
    password: str = Field(default="admin", validation_alias="OPENSEARCH_PASSWORD")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @field_validator("password", mode="after")
    @classmethod
    def _decrypt_password(cls, v):
        return _decrypt(v)


class MemorySettings(BaseSettings):
    """Memory library feature settings."""

    enabled: bool = Field(default=False, validation_alias="MEMORY_ENABLED")
    embedding_model: str = Field(
        default="bge-m3", validation_alias="MEMORY_EMBEDDING_MODEL"
    )
    embedding_base_url: str = Field(
        default="", validation_alias="MEMORY_EMBEDDING_BASE_URL"
    )
    embedding_api_key: str = Field(
        default="", validation_alias="MEMORY_EMBEDDING_API_KEY"
    )
    llm_model: str = Field(default="", validation_alias="MEMORY_LLM_MODEL")
    llm_base_url: str = Field(default="", validation_alias="MEMORY_LLM_BASE_URL")
    llm_api_key: str = Field(default="", validation_alias="MEMORY_LLM_API_KEY")

    # Memory index implementation: "default" (6-field OpenSearch, content in OS)
    # or "simple" (SDK SimpleMemoryIndex, 2-field, content in Redis KV).
    index_type: str = Field(default="default", validation_alias="MEMORY_INDEX_TYPE")
    # OpenSearch index name used by the "default" index implementation.
    index_name: str = Field(
        default="long_term_memory_default",
        validation_alias="VECTOR_STORE_DEFAULT_INDEX_NAME",
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @field_validator("embedding_api_key", "llm_api_key", mode="after")
    @classmethod
    def _decrypt_api_keys(cls, v):
        return _decrypt(v)


class CheckpointerSettings(BaseSettings):
    """Checkpointer feature toggles."""

    fast_checkpointer_enabled: bool = Field(
        default=True, validation_alias="FAST_CHECKPOINTER_ENABLED"
    )
    sentinel_ttl_seconds: int = Field(
        default=86400, validation_alias="FAST_CHECKPOINTER_SENTINEL_TTL_SECONDS"
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class CodeExecutionSettings(BaseSettings):
    """代码节点本地执行模式配置。

    LOCAL_CODE_EXEC_MODE 环境变量控制代码节点的本地执行方式：
    - inprocess: 进程内 exec() 执行（默认，高性能，无隔离）
    - subprocess: 子进程执行（有进程级隔离，但启动开销约 50-200ms）

    ALLOW_LOCAL_CODE_EXEC 控制是否允许本地代码执行：
    - false（默认）: 拒绝本地执行，必须使用沙箱模式
    - true: 允许本地执行（⚠️ 仅限可信内网环境，无安全隔离）
    """

    local_exec_mode: Literal["inprocess", "subprocess"] = Field(
        default="inprocess",
        validation_alias="LOCAL_CODE_EXEC_MODE",
    )
    allow_local_exec: bool = Field(
        default=False,
        validation_alias="ALLOW_LOCAL_CODE_EXEC",
    )
    # 本地执行的兜底超时（秒）：异常处理未配 exceptionProcess.timeout 时使用。
    # 与沙箱超时（SECURITY_SANDBOX_TIMEOUT）解耦，避免混用。
    local_exec_timeout: int = Field(
        default=900,
        gt=0,
        validation_alias="LOCAL_CODE_EXEC_TIMEOUT",
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class ConversationVariableSettings(BaseSettings):
    """会话变量存储配置。"""

    ttl_seconds: int = Field(
        default=259200, validation_alias="CONVERSATION_VARIABLE_STORE_TIME"
    )

    # 对话历史 Redis key 的过期时间（压测等场景可调短以控制内存）
    conversation_ttl_seconds: int = Field(
        default=86400, validation_alias="CONVERSATION_TTL_SECONDS"
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class OpenJiuwenKBSettings(BaseSettings):
    """openjiuwen 知识库配置。"""

    store_provider: str = Field(
        default="milvus", validation_alias="OPENJIUWEN_STORE_PROVIDER"
    )
    distance_metric: str = Field(
        default="cosine", validation_alias="OPENJIUWEN_DISTANCE_METRIC"
    )
    chunk_size: int = Field(default=512, validation_alias="OPENJIUWEN_CHUNK_SIZE")
    chunk_overlap: int = Field(
        default=50, validation_alias="OPENJIUWEN_CHUNK_OVERLAP"
    )
    milvus_uri: str = Field(
        default="./data/milvus_kb.db", validation_alias="OPENJIUWEN_MILVUS_URI"
    )
    milvus_token: str = Field(default="", validation_alias="OPENJIUWEN_MILVUS_TOKEN")
    milvus_database: str = Field(
        default="default", validation_alias="OPENJIUWEN_MILVUS_DATABASE"
    )
    chroma_path: str = Field(
        default="./chroma_data", validation_alias="OPENJIUWEN_CHROMA_PATH"
    )
    pg_uri: str = Field(default="", validation_alias="OPENJIUWEN_PG_URI")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class KnowledgeBaseSettings(BaseSettings):
    """知识库检索（LakeSearch 等）出站 HTTP 客户端配置。

    KB_SSL_VERIFY 控制知识库检索端点的 TLS 证书校验：
    - false（默认）：不校验，对齐旧版（旧版 HttpClientUtils.createIgnoreVerifySsl
      主动不校验），内网自签证书环境可直接连通；
    - true：恢复校验，适用于端点使用受信任证书的场景。
    """

    ssl_verify: bool = Field(default=False, validation_alias="KB_SSL_VERIFY")

    @field_validator("ssl_verify", mode="before")
    @classmethod
    def _empty_str_to_false(cls, v):
        """K8s YAML 中空字符串 value: '' 会导致 bool 解析失败，需转为 False。"""
        if v == "" or v is None:
            return False
        return v

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class Settings:
    server = ServerSettings()
    llm = LLMSettings()
    object_storage = ObjectStorageSettings()
    health_check = HealthCheckSettings()
    security_sandbox = SecuritySandboxSettings()
    workflow_log = WorkflowLogSettings()
    llm_call_logging = LlmCallLoggingSettings()
    cache = CacheSettings()
    skill_storage = SkillStorageSettings()
    opensearch = OpenSearchSettings()
    memory = MemorySettings()
    checkpointer = CheckpointerSettings()
    otel = OtelSettings()
    code_execution = CodeExecutionSettings()
    conversation_variable = ConversationVariableSettings()
    openjiuwen_kb = OpenJiuwenKBSettings()
    kb = KnowledgeBaseSettings()


settings = Settings()
