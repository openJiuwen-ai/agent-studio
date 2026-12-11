# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""
Config bridge: full replica of agent_runtime.common.config.

Provides identical classes: ServerSettings, LLMSettings,
ObjectStorageSettings, HealthCheckSettings, SecuritySandboxSettings, WorkflowLogSettings,
OtelSettings, CacheSettings, SkillStorageSettings, OpenSearchSettings, MemorySettings,
CheckpointerSettings, CodeExecutionSettings, DataBaseSettings, Settings, settings.

All settings are read from environment variables via pydantic-settings,
keeping the same env var names as agent_runtime.
"""

import os
from enum import Enum
from typing import Literal, Optional

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from common_utils.crypto_tool import decrypt
from common_utils.password_provider import get_password_provider


def _decrypt(v):
    """通用解密验证器：尝试解密，失败则返回原文（明文兼容）。"""
    return decrypt(v)


class ServerSettings(BaseSettings):
    host: str = Field(default="127.0.0.1", validation_alias="SERVER_HOST")
    port: int = Field(default=8000, validation_alias="SERVER_PORT")
    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")
    https: bool = Field(default=False, validation_alias="HTTPS")
    tls_cert_path: str = Field(default="", validation_alias="TLS_CERT_PATH")
    tls_key_path: str = Field(default="", validation_alias="TLS_CERT_KEY_PATH")
    tls_key_password: str = Field(default="", validation_alias="TLS_CERT_KEY_PASSWD")
    tls_ciphers: str = Field(default="TLSv1.2 TLSv1.3", validation_alias="TLS_CIPHERS")
    workers: int = Field(default=1, validation_alias="GUNICORN_WORK_NUM")
    nginx_load_balancing: bool = Field(default=False, validation_alias="NGINX_LOAD_BALANCING")
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @field_validator("nginx_load_balancing", mode="before")
    @classmethod
    def _empty_str_to_false(cls, v):
        if v == "" or v is None:
            return False
        return v

    @field_validator("workers", mode="before")
    @classmethod
    def _empty_str_to_default(cls, v):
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
    """模型配置来源策略（与 agent_runtime.common.config.ModelConfigStrategyType 对齐）。"""

    ENV = "env"
    IR = "ir"
    OBS = "obs"


class LLMSettings(BaseSettings):
    api_key: str = Field(default="sk-placeholder", validation_alias="IR_LLM_API_KEY")
    api_base: str = Field(default="", validation_alias="MODEL_ROUTER_API")
    ssl_verify: bool = Field(default=False, validation_alias="IR_LLM_SSL_VERIFY")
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
    model_name: str = Field(default="", validation_alias="IR_LLM_MODEL_NAME")
    temperature: float = Field(default=0.5, validation_alias="IR_LLM_TEMPERATURE")
    top_p: float = Field(default=0.5, validation_alias="IR_LLM_TOP_P")
    max_tokens: int = Field(default=4096, validation_alias="IR_LLM_MAX_TOKENS")
    # 模型配置来源策略: env / ir / obs（默认 obs：OBS 直连，绕过模型路由网关）。
    # obs → client_provider="studio" 进程内直连真实模型；
    # ir  → client_provider="openai" 走 MODEL_ROUTER_API 网关；
    # env → client_provider="openai" 走 IR_LLM_* 环境变量。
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
    # CUSTOM 存储类型 + Local 重构（对齐远程 OBS 存储扩展 f00cd2ba，与 agent_runtime 一致）
    type: str = Field(default="OBS", validation_alias="STORAGE_TYPE")
    custom_module: str = Field(default="", validation_alias="STORAGE_CUSTOM_MODULE")
    custom_class: str = Field(default="", validation_alias="STORAGE_CUSTOM_CLASS")
    local_base_path: str = Field(default="", validation_alias="STORAGE_LOCAL_BASE_PATH")
    local_bucket: str = Field(default="default-bucket", validation_alias="STORAGE_LOCAL_BUCKET")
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

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class OtelSettings(BaseSettings):
    """OpenTelemetry tracer configuration."""

    enabled: bool = Field(default=False, validation_alias="OTEL_ENABLED")
    exporter_type: str = Field(default="console", validation_alias="OTEL_EXPORTER_TYPE")
    exporter_endpoint: str = Field(default="", validation_alias="OTEL_EXPORTER_ENDPOINT")
    protocol: str = Field(default="grpc", validation_alias="OTEL_PROTOCOL")
    headers: dict[str, str] = Field(default_factory=dict, validation_alias="OTEL_HEADERS")
    service_name: str = Field(
        default="agent-builder", validation_alias="OTEL_SERVICE_NAME"
    )
    service_version: str = Field(default="", validation_alias="OTEL_SERVICE_VERSION")
    sample_rate: float = Field(default=1.0, validation_alias="OTEL_SAMPLE_RATE")
    schedule_delay_millis: int = Field(
        default=5000, validation_alias="OTEL_SCHEDULE_DELAY_MILLIS"
    )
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
    max_cache_data_size: int = Field(
        default=2 * 1024 * 1024, validation_alias="MAX_CACHE_DATA_SIZE"
    )
    ir_cache_enable: bool = Field(default=True, validation_alias="IR_CACHE_ENABLE")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class SkillStorageSettings(BaseSettings):
    """Skill 文件存储路径配置。"""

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
    index_type: str = Field(default="default", validation_alias="MEMORY_INDEX_TYPE")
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
    """代码节点本地执行模式配置。"""

    local_exec_mode: Literal["inprocess", "subprocess"] = Field(
        default="inprocess",
        validation_alias="LOCAL_CODE_EXEC_MODE",
    )
    allow_local_exec: bool = Field(
        default=False,
        validation_alias="ALLOW_LOCAL_CODE_EXEC",
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


class DataBaseSettings(BaseSettings):
    password_provider_type: Literal["DEFAULT", "CUSTOM"] = Field(
        default="DEFAULT", validation_alias="DATASOURCE_PASSWORD_PROVIDER_TYPE"
    )
    password_provider_module: str = Field(
        default="", validation_alias="DATASOURCE_PASSWORD_PROVIDER_MODULE"
    )
    password_provider_class: str = Field(
        default="", validation_alias="DATASOURCE_PASSWORD_PROVIDER_CLASS"
    )
    db_type: Literal["mysql", "gaussdb", "postgresql"] = Field(
        default="mysql", validation_alias="STORE_DB_TYPE"
    )
    host: str = Field(default="", validation_alias="STORE_DB_HOST")
    port: str = Field(default="", validation_alias="STORE_DB_PORT")
    user: str = Field(default="", validation_alias="STORE_DB_USER")
    password: str = Field(default="", validation_alias="STORE_DB_PASSWORD")
    database: str = Field(default="", validation_alias="STORE_DB_DATABASE")
    db_schema: str = Field(default="", validation_alias="STORE_DB_SCHEMA")
    sslmode: str = Field(default="disable", validation_alias="STORE_DB_SSLMODE")
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @model_validator(mode="after")
    def _resolve_password(self):
        if self.password_provider_type == "CUSTOM":
            provider = get_password_provider(
                custom_module=self.password_provider_module,
                custom_class=self.password_provider_class,
            )
            self.password = provider.get_password(self.password)
        elif self.password_provider_type == "DEFAULT":
            if self.password:
                provider = get_password_provider()
                self.password = provider.get_password(self.password)
        else:
            raise ValueError(
                f"Unsupported DATASOURCE_PASSWORD_PROVIDER_TYPE: "
                f"{self.password_provider_type}, must be 'DEFAULT' or 'CUSTOM'"
            )
        return self


class BuilderLoggingSettings(BaseSettings):
    """Builder 日志根目录设置（DEF-05 §5.5，SYNC-01 P3.3 从旧分支移植）。

    只暴露 ``LOGGING_LOG_PATH``——日志根目录。其余日志参数（轮转值、文件名、
    输出方式、等级、格式）由 ``init_logger`` 用冻结常量固定，不在此处开放覆盖，
    避免运行配置绕过冻结契约（VEC-01）。生产值由部署固定为
    ``/opt/cloud/logs/agent-builder``；本地缺省指向仓库内日志目录。
    """

    log_path: str = Field(
        default=os.path.join(
            os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            ),
            "logs",
        ),
        validation_alias="LOGGING_LOG_PATH",
    )


class Settings:
    server = ServerSettings()
    llm = LLMSettings()
    object_storage = ObjectStorageSettings()
    health_check = HealthCheckSettings()
    security_sandbox = SecuritySandboxSettings()
    workflow_log = WorkflowLogSettings()
    cache = CacheSettings()
    skill_storage = SkillStorageSettings()
    opensearch = OpenSearchSettings()
    memory = MemorySettings()
    checkpointer = CheckpointerSettings()
    otel = OtelSettings()
    code_execution = CodeExecutionSettings()
    db_config = DataBaseSettings()
    logging = BuilderLoggingSettings()


settings = Settings()
