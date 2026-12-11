# 开发态/运行态分离部署使用指南

> 适用分支：`hotfix/v0.2.1`（v0.2.1.x）。内容依据该分支代码与 `deploy/` 配置整理。
>
> 面向"开发平台与运行平台分开部署"的场景：开发态负责编排、调试、发布；运行态只负责执行已发布的智能体/工作流。

## 1. 能力边界

先明确本分支**能做什么**和**不能做什么**，避免按 2.0 的能力预期来部署。

| 能力 | hotfix/v0.2.1 | 说明 |
|------|---------------|------|
| 运行态独立部署（只装 studio-runtime） | 支持 | 运行态只依赖 Redis + 存储，不依赖 manager / builder |
| 运行态从本地路径加载存储 | 支持 | `STORAGE_TYPE=LOCAL` |
| 运行态对接自定义存储 | 支持 | `STORAGE_TYPE=CUSTOM` |
| 模型配置由运行态直连（不经 manager） | 支持 | `MODEL_CONFIG_STRATEGY=obs`（默认） |
| 运行时资产一键导出/导入（ZIP + manifest） | **不支持** | 该能力在 `studio-2.0-dev` 才引入（GitCode !2485 / GitHub #1256）；本分支需在存储层手工同步资产 |
| 运行态 API 鉴权 | **不支持** | runtime 不校验 token，需网关 / 网络策略兜底 |
| SQL 节点 | 受限 | 依赖 manager，运行态不部署 manager 时不可用 |

## 2. 运行态的依赖与数据流

### 2.1 依赖

| 依赖 | 必填 | 用途 | 缺失后果 |
|------|------|------|----------|
| Redis 7.x | 是 | 启动时 ping 校验，失败直接退出；承载 checkpoint、会话历史、执行状态、终止广播、发布元数据缓存、环境变量 | 容器 CrashLoopBackOff |
| 存储（OBS / LOCAL / CUSTOM） | 是 | 读取 IR、发布元数据、模型配置与凭证、知识库连接、技能包 | 资产读取失败 |
| studio-manager | 否 | 仅 SQL 节点回调（`AGENT_MANAGER_ENDPOINT`） | SQL 节点执行失败 |
| OpenSearch | 否 | 记忆库向量存储 | 记忆库降级不可用 |
| 沙箱服务 | 否 | 代码节点沙箱（`SECURITY_SANDBOX_SERVER`） | 回退本地执行 |

### 2.2 运行态读取的对象（存储布局）

桶 = `DATASOURCE_OBS_BUCKET`；LOCAL 模式实际路径 = `{STORAGE_LOCAL_BASE_PATH}/{STORAGE_LOCAL_BUCKET}/{objectKey}`（与 Java 侧 `LocalFileStoreImpl` 对齐）。

| 资产 | object key | 备注 |
|------|-----------|------|
| 智能体 IR（草稿） | `agent/ir/{agentId}/{agentId}.json` | 前缀可用 `AGENT_IR_OBS_PATH` 覆盖（默认 `agent/ir`） |
| 智能体 IR（发布版本） | `agent/ir/{agentId}/{agentId}_{version}.json` | |
| 工作流 IR（草稿 / 发布版本） | `workflow/ir/{workflowId}/{workflowId}.json`、`workflow/ir/{workflowId}/{workflowId}_{version}.json` | 前缀 `WORKFLOW_IR_OBS_PATH`（默认 `workflow/ir`） |
| 子智能体 / 子工作流 IR | 父 IR 内嵌的 `ir_path`（如 `workflow/ir/{childId}/{childId}_{version}.json`） | 共享子资源按父 IR 内嵌路径加载 |
| 发布元数据 | `metadata/{id}/{id}_latest.json` | `version=latest` 时解析实际版本号 |
| 模型服务 | `model-service/ir/{modelServiceId}.json` | `MODEL_CONFIG_STRATEGY=obs` 时读取 |
| 模型凭证 | `model-auth/auth/{projectId}/{providerId}/{authId}.json` | `authId` 为空时列举 `model-auth/auth/{projectId}/{providerId}/` 按 workspace 匹配；平台模型（`project_id=SYSTEM`）改用调用方 projectId（本分支 runtime 固定回退为 `0`） |
| 知识库连接 | `kb-connection/ir/connection/{connectionId}.json` | |
| 知识库 | `kb-connection/ir/knowledge-base/{knowledgeBaseId}.json` | |
| 技能包 | IR `configs.skills.skill_info[].skill_path` 指向的 ZIP 对象 | 运行态下载解压到 `SKILL_STORAGE_DIR`（默认 `/opt/tmp/agent`） |
| 环境变量副本 | `workflow/ir/{id}/{id}_{version}_env.json`、`agent/ir/{id}/{id}_{version}_env.json` | manager 发布时写入；**本分支 runtime 不读取**，环境变量以 Redis 为准 |

> `AGENT_IR_OBS_PATH` / `WORKFLOW_IR_OBS_PATH` 如需修改，必须与开发态 manager 写入的路径一致，否则运行态读不到 IR。

### 2.3 运行态读取的 Redis key

| key | 写入方 | 说明 |
|-----|--------|------|
| `agent-builder:agent:metadata:{id}:latest` | manager | 发布元数据缓存（TTL 10 天）；缺失时回退 `metadata/{id}/{id}_latest.json` 并回填 |
| `environment:{environmentId}:workspaceId:{workspaceId}` | manager | 环境变量（JSON 数组；`secret=true` 的值为密文） |
| `project:{projectId}:default_environment` | manager | 项目默认环境；直连未传 `environment_id` 时兜底 |
| `release_web_rel_{shortCode}` | 运行态（`POST /v1/{project_id}/releases`，manager 通过 Feign 触发） | 网页发布短链信息（仅 `/v1/agents/chat/{short_code}` 等入口使用）；**无存储回退**，缺失即 404 |

会话历史、执行状态、checkpoint 由运行态自己写入，不需要从开发态同步。

四类 key 中只有 `environment:{envId}:workspaceId:{wsId}` 是硬依赖（缺失时静默降级为不加载变量）；`project:{projectId}:default_environment` 可由调用方显式传 `environment_id` 绕开；`agent-builder:agent:metadata:{id}:latest` 可回退存储；`release_web_rel_{shortCode}` 只影响网页短链入口。共享存储 + 独立 Redis 时各类 key 的处理方式见 3.4。

### 2.4 环境变量解析顺序

1. 请求 query 传 `environment_id` / `workspace_id`：直接使用。
2. 缺省时：`environment_id` 取 Redis `project:{projectId}:default_environment`，`workspace_id` 取 IR `metadata.workspaceId`。
3. Redis 读不到：不加载变量，IR / 模型 apiUrl 中的 `${_env.plugin_url_params.VAR}` 占位符解析失败报错。
4. 请求体 `environment`：仅在 Redis 未加载到变量时作为兜底，且**只覆盖工作流节点 / MCP URL 的 `_env`**——结构必须是 `{"plugin_url_params": {...}}`（平铺的 `{"KEY": "value"}` 不会被解析）。**模型 `apiUrl` 中的占位符不读请求体**，只读 Redis 加载结果（`StudioModelClient` 取请求上下文的 `env_variables`），因此模型 apiUrl 用了占位符时必须同步 `environment:` key。

## 3. 三种分离形态

### 3.1 形态 A：共享存储 + 共享 Redis（改动最小）

开发态与运行态指向同一套 OBS 与 Redis，只是进程 / 集群 / 网络分开。

- 优点：发布即生效，无需同步；环境变量、发布元数据天然一致。
- 缺点：运行态可读开发态全部资产；共享 Redis 意味着会话与执行状态互通；隔离不彻底。
- 适用：开发 / 测试环境，或运行态与开发态在同一安全域内的生产。

### 3.2 形态 B：独立存储 + 独立 Redis（完全隔离）

运行态使用自己的 OBS 桶（或 LOCAL 目录）与自己的 Redis，资产由发布流水线从开发态存储同步到运行态存储。

- 优点：生命周期与数据完全隔离，运行态可离线、可多中心。
- 缺点：需要自建同步流程（见第 5 节）；环境变量需同步 Redis key（或由调用方传 `environment`，覆盖范围见 2.4）。

### 3.3 形态 C：共享存储 + 独立 Redis（推荐的生产形态）

部署**两套 runtime**，共用同一套 OBS：

- **开发态 runtime**：与 manager 共用 Redis（即 3.1 的形态 A）。manager 的 `agent_runtime_endpoint` 指向它，承接 manager 侧发起的调用（画布试运行、调试、定时触发、发布信息写入）。
- **线上 runtime**：使用自己的 Redis（全部线上副本共用这一套），只承接线上流量，由调用方直连（不经 manager）。

- 优点：发布即生效，无需同步任何对象；试运行链路与 3.1 完全一致，环境变量、会话历史、发布元数据天然可用；线上会话、执行状态、checkpoint、长期记忆与开发态隔离，线上 Redis 可按容量与高可用要求独立规划。
- 缺点：多维护一套 runtime；线上 runtime 的 4 类 key 需处理（见 3.4）；线上流量不经 manager，鉴权与限流需在网关侧自建（见 6.4）。
- 适用：资产无需隔离，但希望隔离线上会话 / 执行状态 / 记忆的生产环境。

> 运行态对对象存储只有读操作（`get_content` / `download_to_file` / `get_object_bytes`），共享存储不存在写冲突。这种形态的隔离边界只有 Redis：草稿 IR 等开发态资产仍可被线上 runtime 读到（如 `agent/ir/{id}/{id}.json`）。

### 3.4 形态 C 线上 runtime 的 Redis 同步清单

以下只针对**线上 runtime**；开发态 runtime 与 manager 共用 Redis，不受本清单影响。

**与开发态耦合的 4 类 key**

| key | 独立 Redis 下的后果 | 处理方式 |
|-----|--------------------|----------|
| `environment:{envId}:workspaceId:{wsId}` | **硬依赖**。读不到返回 `{}` 且不报错，`${_env.plugin_url_params.X}` 占位符解析失败 | 必须同步。manager 侧 TTL 1 天且每天 01:30 从 DB 刷新，一次性拷贝不够，需持续同步（按前缀同步 key，或从 manager DB 定时导出，DB 是权威源） |
| `project:{projectId}:default_environment` | 未传 `environment_id` 时兜底失败，不加载变量 | 调用方每次显式传 `environment_id`；或同步 |
| `agent-builder:agent:metadata:{id}:latest` | `version=latest` 解析 | 无需处理：共享存储下自动回退 `metadata/{id}/{id}_latest.json` 并回填线上 Redis；或直接传明确版本号 |
| `release_web_rel_{shortCode}` | 线上短链入口 404（无存储回退）。manager 的 `agent_runtime_endpoint` 指向开发态 runtime，发布信息写入开发态 Redis | 发布 / 下线时把该 key 同步到线上 Redis；或线上改用带 `project_id` 的直连接口 |

**线上 runtime 自己写入的数据**（与开发态无关，但全部线上副本必须共用同一套 Redis）：checkpoint（会话状态 / 中断恢复）、`exec:{conv}` / `suspend:{conv}` / `cancel:{conv}` 与 `runtime:cancel` 广播、会话变量、questioner 状态、KB 图片 access_key 缓存、IR 二级缓存、长期记忆。

**反向影响**（管理面读 runtime 写入的数据）：

- 会话历史 `{conversationId}_{resourceId}_{userId}[_{versionId}]`：runtime 写入各自的 Redis，manager 直接读开发态 Redis。开发态 UI 只能看到试运行会话，看不到线上会话（删除也无效）；线上"追问"读线上 Redis。调用方可在 body 带 `messages` / `histories`，带了就跳过 Redis 读取。
- 长期记忆两边互不可见。

> 线上流量直连线上 runtime：调用方需自行传 `project_id`、`version`、`environment_id`，鉴权与限流在网关侧自建（runtime 不校验 token，见 6.4）。

**配置要点**

- 指向独立 Redis：`REDIS_MODE` / `REDIS_HOST` / `REDIS_PORT` / `REDIS_DATABASE` / `REDIS_PASSWORD`；集群 `REDIS_CLUSTER_NODES`，哨兵 `REDIS_SENTINEL_NODES` + `REDIS_SENTINEL_MASTER`。
- `secret=true` 的环境变量在 Redis 中是密文，运行态负责解密，两端加解密配置必须一致（见 5.3）。

## 4. 部署运行态

### 4.1 K8s

只部署 `deploy/k8s/studio-runtime.yaml`（Deployment + NodePort Service 31014）。

**必填环境变量**

| 变量 | 说明 |
|------|------|
| `REDIS_HOST` / `REDIS_PORT` / `REDIS_PASSWORD` / `REDIS_MODE` | 单机；集群用 `REDIS_CLUSTER_NODES`，哨兵用 `REDIS_SENTINEL_*` |
| `DATASOURCE_OBS_SERVER` / `DATASOURCE_OBS_BUCKET` / `DATASOURCE_OBS_AK` / `DATASOURCE_OBS_SK` | OBS / S3 / MinIO |
| `DATASOURCE_OBS_ENABLE_SSL` / `DATASOURCE_OBS_PATH_STYLE` | 默认 `false` / `path` |
| `PORT` | 默认 `31014` |

**常用选填**

| 分组 | 变量 |
|------|------|
| 模型 | `MODEL_CONFIG_STRATEGY=obs`（默认）、`MAX_MODEL_SERVICE_CACHE_NUM`、`MAX_MODEL_AUTH_CACHE_NUM`、`MODEL_CACHE_MEM_TTL`、`MODEL_CACHE_REDIS_TTL` |
| 知识库 | `KB_CONFIG_CACHE_TTL`、`KB_SSL_VERIFY` |
| 本地存储 | `STORAGE_TYPE=LOCAL`、`STORAGE_LOCAL_BASE_PATH`、`STORAGE_LOCAL_BUCKET`（需 hostPath 挂载） |
| 自定义存储 | `STORAGE_TYPE=CUSTOM`、`STORAGE_CUSTOM_MODULE`、`STORAGE_CUSTOM_CLASS` |
| SQL 节点 | `AGENT_MANAGER_ENDPOINT`（YAML 默认未声明，需自行添加） |
| 技能 | `SKILL_STORAGE_DIR`（默认 `/opt/tmp/agent`） |
| 代码节点 | `SECURITY_SANDBOX_SERVER`、`SECURITY_SANDBOX_TYPE`、`LOCAL_CODE_EXEC_MODE` |
| 记忆库 | `MEMORY_ENABLED`、`LONG_TERM_MEMORY_ENABLE`、`OPENSEARCH_*`、`MEMORY_*` |
| 可观测 | `OTEL_ENABLED`、`OTEL_EXPORTER_ENDPOINT`、`OTEL_SERVICE_NAME`、`LOG_VERBOSE` |
| 多副本 | `NGINX_LOAD_BALANCING`、`LB_STRATEGY`、`GUNICORN_WORK_NUM` |
| HTTPS | `HTTPS=true`、`TLS_CERT_PATH`、`TLS_CERT_KEY_PATH`、`TLS_CERT_KEY_PASSWD` |
| API 文档 | `API_DOCS_ENABLED=true` → `/runtime/docs`、`/runtime/openapi.json` |

**LOCAL 模式挂载示例**

```yaml
spec:
  template:
    spec:
      volumes:
        - name: storage-data
          hostPath:
            path: /data/storage
            type: DirectoryOrCreate
      containers:
        - name: container-studio-runtime
          volumeMounts:
            - name: storage-data
              mountPath: /data/storage
```

环境变量：`STORAGE_TYPE=LOCAL`、`STORAGE_LOCAL_BASE_PATH=/data/storage`、`STORAGE_LOCAL_BUCKET=agent-builder`。对象落在 `/data/storage/agent-builder/{objectKey}`。存储模式说明见[开发指南 — 存储配置与扩展](./development-guide.md#存储配置与扩展)。

**启动与验证**

```bash
kubectl apply -f deploy/k8s/studio-runtime.yaml
kubectl get pods -l app=studio-runtime
kubectl logs -f deployment/studio-runtime
curl http://<节点IP>:31014/v1/health
```

### 4.2 Docker Compose

仓库 `deploy/docker-compose.yml` 的 `studio-runtime` 依赖内置 `redis` 与 `minio`。运行态独立部署时，用外部 Redis / OBS 可只起 runtime（需去掉 `depends_on`），或用一个最小编排：

```yaml
services:
  redis:
    image: redis:7
    command: ["redis-server", "--appendonly", "yes"]
    volumes: ["redis_data:/data"]

  studio-runtime:
    image: studio-runtime:<tag>
    user: "1000:1000"
    ports: ["31014:31014"]
    volumes: ["runtime_logs:/opt/cloud/logs"]
    environment:
      PORT: "31014"
      REDIS_HOST: redis
      REDIS_PORT: "6379"
      REDIS_MODE: single
      DATASOURCE_OBS_SERVER: http://<OBS_ENDPOINT>:9000
      DATASOURCE_OBS_BUCKET: <BUCKET>
      DATASOURCE_OBS_AK: <AK>
      DATASOURCE_OBS_SK: <SK>
      DATASOURCE_OBS_ENABLE_SSL: "false"
      DATASOURCE_OBS_PATH_STYLE: path
      MODEL_CONFIG_STRATEGY: obs
      EXECUTION_STATE_STORAGE_MEDIUM: redis
      LOGGING_LOG_PATH: /opt/cloud/logs/
    depends_on: [redis]

volumes:
  redis_data:
  runtime_logs:
```

> 容器启动脚本按 `PORT` 监听（`--host 0.0.0.0 --port ${PORT}`），不要只设 `SERVER_PORT`。
>
> `deploy/deploy.sh` 的 `start` / `all` 会拉起全部服务；只起运行态请直接用 `docker compose up -d studio-runtime`。

## 5. 资产同步（形态 B；形态 C 只需处理第 7 项）

### 5.1 同步范围

以"一个要上线的应用"为单位（形态 C 共享存储，1–6 项无需同步，只需按 3.4 处理第 7 项的 Redis key）：

1. 根 IR：`agent/ir/{id}/` 或 `workflow/ir/{id}/`（发布版本 `{id}_{version}.json`；草稿 `{id}.json` 按需）。
2. 子资源：父 IR 内嵌 `ir_path` 指向的子智能体 / 子工作流 IR。
3. 发布元数据：`metadata/{id}/{id}_latest.json`（使用 `version=latest` 时必需）。
4. 模型：`model-service/ir/{modelServiceId}.json` + `model-auth/auth/{projectId}/{providerId}/`（ID 来自 IR 节点 `configs.modelConfig.modelName` 与 `extension.authId`）。
5. 知识库：`kb-connection/ir/connection/`、`kb-connection/ir/knowledge-base/`（IR 知识检索节点引用的库）。
6. 技能：IR `configs.skills.skill_info[].skill_path` 指向的 ZIP。
7. Redis：`environment:{envId}:workspaceId:{wsId}`（模型 apiUrl 含占位符时必须同步；仅工作流 / MCP 的 `_env` 可改由调用方传 `environment` 兜底）、`project:{projectId}:default_environment`（或调用方显式传 `environment_id`）、`release_web_rel_{shortCode}`（使用网页短链入口时）。

### 5.2 同步方式

OBS / S3（MinIO 示例）：

```bash
# 整桶镜像（首次）
mc mirror --overwrite dev/agent-builder run/agent-builder

# 只同步一个应用 + 依赖
mc cp --recursive dev/agent-builder/agent/ir/<agentId>/ run/agent-builder/agent/ir/<agentId>/
mc cp --recursive dev/agent-builder/metadata/<agentId>/ run/agent-builder/metadata/<agentId>/
mc cp --recursive dev/agent-builder/model-service/ir/ run/agent-builder/model-service/ir/
mc cp --recursive dev/agent-builder/model-auth/auth/ run/agent-builder/model-auth/auth/
mc cp --recursive dev/agent-builder/kb-connection/ir/ run/agent-builder/kb-connection/ir/
```

AWS S3 兼容：

```bash
aws s3 sync s3://<dev-bucket>/agent/ir/<agentId>/ s3://<run-bucket>/agent/ir/<agentId>/ \
  --endpoint-url http://<OBS_ENDPOINT>:9000
```

LOCAL 模式：

```bash
rsync -av /data/dev-storage/agent-builder/ /data/run-storage/agent-builder/
```

### 5.3 同步后注意

- 模型 / KB 配置有缓存：`MODEL_CACHE_MEM_TTL`（默认 60s）、`MODEL_CACHE_REDIS_TTL`（默认 300s）、`KB_CONFIG_CACHE_TTL`（默认 300s）。同步后最长等一个 TTL，或重启 runtime。
- 密文资产（模型凭证、MCP serviceConfig、secret 环境变量）不解密同步，两端加解密实现必须一致。默认 `system_crypt_name=NO_OP_CIPHER`（Java）/ `plain`（Python）为不加密；自定义实现见[开发指南 — 加解密扩展](./development-guide.md#加解密扩展)。
- 同名模型 / 凭证冲突由同步策略（覆盖 / 跳过）决定，建议按 `projectId` 维度整体覆盖。

## 6. 调用运行态

### 6.1 工作流

```bash
curl -N -X POST "http://<RUNTIME_HOST>:31014/v1/<project_id>/workflows/<workflow_id>/conversations/<conversation_id>?version=latest&workspace_id=<workspace_id>&environment_id=<environment_id>" \
  -H "Content-Type: application/json" \
  -H "stream: true" \
  -d '{"inputs": {"query": "你好"}, "enable_history": true}'
```

### 6.2 智能体

单智能体（ReAct）/ 多智能体（Controller）由 IR `configs.mode` 决定。

```bash
curl -N -X POST "http://<RUNTIME_HOST>:31014/v1/<project_id>/agents/<agent_id>/conversations/<conversation_id>?version=latest&workspace_id=<workspace_id>" \
  -H "Content-Type: application/json" \
  -H "stream: false" \
  -d '{"query": "你好", "agent_type": "auto", "enable_history": true}'
```

### 6.3 参数说明

| 参数 | 位置 | 说明 |
|------|------|------|
| `project_id` | path | **必须等于 IR `metadata.projectId`**，否则 403 |
| `workflow_id` / `agent_id` | path | 应用 ID |
| `conversation_id` | path | 会话 ID（多轮对话保持一致） |
| `version` | query | `latest` = 最新发布版本（读 `metadata/{id}/{id}_latest.json`）；具体版本号 = `{id}_{version}.json`；不传 = 草稿 IR |
| `environment_id` | query | 环境 ID；不传则用 Redis 项目默认环境 |
| `workspace_id` | query | 工作空间 ID；不传则用 IR `metadata.workspaceId` |
| `stream` | header | `true`（默认，SSE）/ `false`（JSON） |
| `inputs` / `query` | body | 工作流用 `inputs.query`；智能体用 `query` |
| `environment` | body | Redis 未加载到环境变量时的兜底；仅覆盖工作流 / MCP 的 `_env`，需 `{"plugin_url_params": {...}}` 结构，模型 apiUrl 占位符不生效（见 2.4） |
| `messages` / `histories` | body | 携带会话历史时跳过 Redis 读取 |
| `userId` | body | 未带 `X-Auth-Token` 时的用户标识（默认 `testUser`） |

响应：SSE 帧字段为 `event` / `data` / `executionId` / `index` / `createdTime`；工作流终态 `end`，智能体终态 `done`。完整契约见 `docs/api/studio-runtime/openapi.yaml`。

### 6.4 鉴权

runtime **不校验** token：`X-Auth-Token`（格式 `userId|projectId`）或 `AGENT_SID` Cookie 只用于派生 `user_id`；不带时取 body `userId`，再缺省 `testUser`。生产必须在网关 / Ingress / 网络策略上做鉴权与限流，不要把 31014 直接暴露到公网。

## 7. 验证清单

| 检查项 | 方法 |
|--------|------|
| 进程健康 | `curl http://<host>:31014/v1/health` 返回 200 |
| Redis 连通 | 启动日志有 `Redis connection check passed`，无 `Redis client initialization failed` |
| 存储连通 | 启动日志 `S3 async storage client initialized`（OBS）；LOCAL 模式确认目录可读 |
| IR 可读 | 调用一次工作流；失败时看日志 `Failed to load IR from ...` |
| 发布版本解析 | `version=latest` 正常；报 `use latest publish version need republish first` 说明 `metadata/{id}/{id}_latest.json` 未同步 |
| 项目权限 | 403 且日志 `Project permission denied`： `project_id` 与 IR `metadata.projectId` 不一致 |
| 模型可用 | LLM 节点成功；失败时确认 `model-service/ir`、`model-auth/auth` 已同步且缓存已过期或已重启 |
| 环境变量 | IR / 模型 URL 含 `${_env.plugin_url_params.X}` 时能解析；否则确认 Redis `environment:{envId}:workspaceId:{wsId}` |
| 形态 C 线上 Redis | 线上 runtime 的 Redis 中存在 `environment:*`、`project:*:default_environment`；线上会话历史在 Redis 可读（`{conversationId}_{resourceId}_{userId}`）；manager 的 `agent_runtime_endpoint` 仍指向开发态 runtime |
| 技能 | 含 Skill 的智能体首次运行日志出现 `[SkillDownload] Downloaded <name>` |
| SQL 节点 | 未部署 manager 时应报友好错误（`AGENT_MANAGER_ENDPOINT` 为空） |

## 8. 限制与注意事项

- **SQL 节点**：执行依赖 manager 的数据源 API，运行态不部署 manager 时不可用（`agent-runtime/jiuwen/extension/workflow_node/flow_sql.py`）。
- **深度研究**：`agent_type=deepresearch` 直接返回 400（不支持）。
- **草稿 IR**：不带 `version` 会执行草稿 `{id}.json`；生产建议固定 `version=latest` 或具体版本号。
- **版本新鲜度校验**：草稿模式下 body `version` 与 IR `metadata.updatedAt` 不一致会 403。
- **多副本**：Redis 是必需的（checkpoint、终止广播、会话）；多 worker 用 `NGINX_LOAD_BALANCING=true`，SSE 场景建议 `LB_STRATEGY=least_conn`。
- **技能目录**：`SKILL_STORAGE_DIR` 需可写；多副本各实例独立下载解压。
- **代码节点**：未配置 `SECURITY_SANDBOX_SERVER` 时回退本地执行；`LOCAL_CODE_EXEC_MODE=inprocess`（默认）无隔离。
- **模型凭证定位**：本分支 runtime 的请求上下文只保留 `X-Auth-Token` / `Cookie` / `x-language` / `accept-language`，因此模型凭证解析的调用方 projectId 固定回退为 `0`、workspace 为空；平台模型的凭证需位于 `model-auth/auth/0/{providerId}/` 下。
- **网页发布短链**：`/v1/agents/chat/{short_code}` 依赖 Redis `release_web_rel_{shortCode}`（由运行态 `POST /v1/{project_id}/releases` 写入，无存储回退）。形态 C 下 manager 的 `agent_runtime_endpoint` 指向开发态 runtime，发布信息写入开发态 Redis，线上短链入口需同步该 key 到线上 Redis；或改用带 `project_id` 的直连接口。
- **独立 Redis（形态 C）**：线上 runtime 的会话历史、长期记忆与开发态隔离；开发态 UI 只能看到试运行会话，看不到线上会话，详见 3.4。

## 9. 升级提示（与 studio-2.0-dev 的差异）

`studio-2.0-dev` 已引入"运行时资产导出（ZIP + manifest，runtime 零改动）"（GitCode !2485 / GitHub #1256，2026-10-20 合入），可按应用维度一键导出并在运行态解压加载，替代本指南第 5 节的手工同步；后续修复见 GitCode !2545 / GitHub #1346。升级到 2.0 后请以对应分支的文档为准。
