# Beta5 升级部署指南

> 本文面向从 Beta4 及更早版本升级到 **Beta5** 的部署场景，重点说明本版本的**架构整改**与**环境变量变化**。新增部署可参考 [安装部署指南](./deploy-service.md)，本文不再重复通用步骤。
>
> 环境变量以源码 `deploy/k8s/` 目录下的 YAML 为准（`studio-manager.yaml`、`studio-builder.yaml`、`studio-runtime.yaml`、`studio-console.yaml`）。

---

## 一、架构整改概述

Beta5 对执行面做了拆分与下沉，核心变化两点：

1. **移除 `studio-service`**（Java / Spring Boot，端口 31113）。原执行面的 Agent 执行 / 对话 / 模型调用 / 知识检索 等职责被拆解：
   - 模型调用能力迁入 Python 服务；默认使用 OBS 模型配置直连真实模型，不再依赖原 `studio-service` 路由；如部署方另有独立模型网关，仍可显式配置外部网关；
   - NL2 生成、提示词优化、模型调测等“构建期”能力独立为新的 `studio-builder` 微服务。
2. **新增 `studio-builder`**（Python / FastAPI，端口 31015）。承担原嵌在 `studio-runtime` 镜像内的 `agent_builder` 模块——NL2 接口、提示词优化任务、模型调测等，独立构建、独立伸缩。

服务清单变化：

| 服务 | 技术栈 | 端口 | Beta4 及之前 | Beta5 |
|------|--------|------|--------------|-------|
| studio-console | Nginx + Angular | 80 | ✅ | ✅（nginx 上游需重定向，见三） |
| studio-manager | Spring Boot (Java 17) | 31111 | ✅ | ✅ |
| studio-service | Spring Boot (Java 17) | 31113 | ✅ | ❌ **已移除** |
| studio-runtime | Python (FastAPI) | 31014 | ✅ | ✅ |
| studio-builder | Python (FastAPI) | 31015 | ❌ | ✅ **新增** |

> 服务总数不变（仍为 4 个应用服务），但执行面由“一个 Java service”变为“runtime + builder 两个 Python 服务”。
>
> ⚠️ 旧版命名混淆提示已失效：Beta4 文档里“`studio-service` 容器装 Java `studio-runtime` 模块 JAR”的说明不再适用——Beta5 起不再有 `studio-service`，`studio-runtime` 容器即 Python `agent-runtime`。

### 1.1 依赖关系变化

```
Beta4：                       Beta5：
console → manager             console → manager
        → service ──┐                 → runtime  ──┐
        → runtime ──┤                 → builder ──┤
                    │                              │
manager → service（模型路由）   manager → builder（n2l/提示词）
runtime → service（模型路由）   runtime → OBS 直连模型（默认）
                                      └→ 外部模型网关（可选）
```

- `studio-manager` 不再调用 `studio-service`，改调 `studio-builder`（n2l 生成）与 `studio-runtime`。
- `studio-runtime` 不再经 `studio-service` 做模型路由，默认 `MODEL_CONFIG_STRATEGY=obs` 直连真实模型。仅在部署了独立外部模型网关时配置 `MODEL_ROUTER_API`。

---

## 二、环境变量变化

> 标注说明：🆕 新增 · 🗑️ 移除 · 🔁 改名/改默认值。每个服务仅列出**变化项**，未列出的变量与 Beta4 保持一致，详见 `deploy/k8s/<svc>.yaml`。

### 2.1 studio-manager

| 变量 | 变化 | Beta5 取值 / 说明 |
|------|------|-------------------|
| `agent_builder_endpoint` | 🆕 / 🔁（替代 `jiu_wen_service_endpoint`） | `http://studio-builder:31015`，n2l 生成接口调用地址，HTTPS 启动改 `https://` |
| `agent_runtime_endpoint` | 🆕 / 🔁（替代 `jiuwen_base_url`） | `http://studio-runtime:31014`，runtime 调用地址 |
| `jiu_wen_service_endpoint` | 🗑️ | 由 `agent_builder_endpoint` 取代 |
| 对 `studio-service` 的调用 | 🗑️ | manager 不再依赖 service |

其余（数据库 `spring_datasource_*`、Redis `redis_*`、对象存储 `obs_*`、HTTPS `server_ssl_*`、`user_auth_endpoint`、`system_crypt_name`、`auth_sso_validate_url` 等）不变。

### 2.2 studio-runtime

| 变量 | 变化 | Beta5 取值 / 说明 |
|------|------|-------------------|
| `MODEL_ROUTER_API` | 🔁 可选 | 删除旧值 `http://studio-service:31113/v1/agent-builder`；默认不配置。仅使用独立外部模型网关时设置，例如 `https://<model-gateway>/v1/agent-builder`，不得指向 `studio-runtime` 或 `studio-builder` 自身 |
| `MODEL_CONFIG_STRATEGY` | 🔁 默认值 | 默认 `obs`（OBS 直连，绕过模型路由）；可选 `env` / `ir` |

模型缓存、沙箱、OpenSearch、记忆库、`STORE_DB_*`、`IR_LLM_API_KEY`、日志等变量不变。若使用 `MODEL_CONFIG_STRATEGY=ir` 并通过网关解析模型，应同时提供有效的外部 `MODEL_ROUTER_API`。

### 2.3 studio-builder（🆕 全新服务）

完整变量见 `deploy/k8s/studio-builder.yaml`，分组如下：

| 分组 | 变量 | 说明 |
|------|------|------|
| 服务监听 | `SERVER_HOST` / `SERVER_PORT` | `0.0.0.0` / `31015` |
| Redis [必填] | `REDIS_HOST` `REDIS_PASSWORD` `REDIS_PORT` `REDIS_MODE` `REDIS_DATABASE`（集群 `REDIS_CLUSTER_NODES`、哨兵 `REDIS_SENTINEL_MASTER` `REDIS_SENTINEL_NODES`） | 与 studio-runtime 同一套 Redis 语义 |
| 对象存储 [必填] | `DATASOURCE_OBS_SERVER` `DATASOURCE_OBS_BUCKET` `DATASOURCE_OBS_AK` `DATASOURCE_OBS_SK` `DATASOURCE_OBS_ENABLE_SSL` | 与 studio-runtime 一致 |
| 模型配置 | `MODEL_CONFIG_STRATEGY` | 默认 `obs` |
| 外部模型网关 [选填] | `MODEL_ROUTER_API` | 默认不配置；仅接入独立外部模型网关时填写 `https://<model-gateway>/v1/agent-builder`，不得填写旧 `studio-service:31113`，也不得指向 builder 自身 |
| 提示词任务持久化 [选填] | `STORE_DB_TYPE`（mysql/gaussdb）`STORE_DB_HOST` `STORE_DB_PORT` `STORE_DB_USER` `STORE_DB_PASSWORD` `STORE_DB_DATABASE`（默认 `agent-builder`）`STORE_DB_SCHEMA` `STORE_DB_SSLMODE` | 不填则仅存内存；与 runtime 共用同一套 `STORE_DB_*` 语义 |
| 日志 | `JIUWEN_LOG_FILE` `JIUWEN_LOG_PATH` `JIUWEN_LOGGING_LOG_FILE` `LOGGING_LOG_PATH` `TGF_LOG_DIR` `LOG_VERBOSE` | 默认写到 `/opt/cloud/logs/` |

> studio-builder 启动时会按需初始化提示词优化任务所需的存储表；`studio-manager` 负责主业务表。`STORE_DB_*` 未完整配置时，提示词任务存储不可按数据库持久化。

### 2.4 studio-service（🗑️ 整体移除）

以下变量随服务一并废弃，升级时从编排中清除，无需再配置：

```
spring_datasource_*   redis_*   obs_*   storage_*   user_auth_endpoint
agent_manager_endpoint   jiuwen_base_url   server_ssl_*   koosearch_endpoint
system_crypt_name   auth_sso_validate_url
```

### 2.5 studio-console

console 容器本身无新增环境变量，但其 nginx 上游（`backend.conf`）需要重定向：

| nginx 变量 | Beta4 | Beta5 |
|-----------|-------|-------|
| `manager_backend` | `studio-manager` | `studio-manager`（不变） |
| `service_backend` | `studio-service:31113` | **需移除** |

> 不要把旧 `$service_backend:31113` location 机械改成 Runtime。Beta5 标准路由中，`/v1/agent-builder/chat/completions`、`/v1/agent-builder/embeddings`、`/v1/agent-builder/rerank` 直达 Builder，`/v1/.*/agents/.*/conversations/.*/additional-questions`、`/v1/.*/agents/.*/conversations` 和 `/v1/.*/workflows/.*/conversations` 直达 studio-runtime，其余 `/v1`、`/v2` 请求默认进入 Manager，再由 Manager 按业务语义调用 Runtime 或 Builder。升级时应整体替换为发版包 `deploy/config/nginx-https.conf`（K8s 场景使用 `studio-console.yaml` 中对应配置），不要手工维护旧路由清单。

---

## 三、升级步骤

### 3.1 K8s 部署升级

```
步骤1            步骤2            步骤3                步骤4
删除 service  →  apply builder  →  滚动更新 manager/runtime  →  更新 console
```

```bash
cd deploy/k8s   # 或部署包的 k8s/ 目录

# 1) 移除 studio-service（K8s 目录下已无 studio-service.yaml，直接删除旧资源）
kubectl delete deployment studio-service -n default
kubectl delete svc studio-service -n default || true

# 2) 部署新增的 studio-builder
kubectl apply -f studio-builder.yaml

# 3) 滚动更新 manager / runtime（环境变量已变更）
kubectl apply -f studio-manager.yaml
kubectl apply -f studio-runtime.yaml

# 4) 更新 console（nginx 上游重定向）
kubectl apply -f studio-console.yaml

# 观察
kubectl get pods -l app=studio-builder
kubectl rollout status deployment/studio-manager
kubectl rollout status deployment/studio-runtime
```

升级前后校验各 YAML 的 `env` 段已按本文二节调整；镜像 tag 切到 Beta5 版本。

### 3.2 Docker Compose 部署升级

> Beta5 起 `deploy.sh` 在 `infra` / `start` / `restart` / `update` 前校验 `SPRING_DATASOURCE_PASSWORD`、`OBS_AK`、`OBS_SK`（启用日志栈还校验 `GRAFANA_ADMIN_PASSWORD`），空值与弱口令直接退出。存量部署的 `.env` 还是 Beta4 的默认值，MySQL 数据卷里的 root 口令也仍是 `123456`：要先改数据卷里的口令，再改 `.env`，顺序不能反。

升级前备份数据库与 `.env`。从改密到新容器起来前，旧应用可能连不上 MySQL，安排在维护窗口内操作。

下文维护命令统一经 `bash deploy.sh compose ...` 透传：在线模式下 `STUDIO_*_IMAGE` 由 `deploy.sh` 根据 `.env` 导出，直接执行 `docker compose exec` 会报 `studio-console has neither an image nor a build context specified`。

```bash
cd <项目根目录>/deploy

# 1) 先在 MySQL 还在运行时改掉数据卷里的 root 口令（此时 .env 可以还是旧值）
#    旧口令是 Beta4 默认的 123456，改过就用实际值；<强口令> 用 openssl rand -base64 24 生成。
#    exec 经容器内 socket 认证的是 'root'@'localhost'；应用从 3306 连进来用的是 'root'@'%'，两个都要改。
#    只写 -p，由 mysql 交互提示输入口令（不回显，也不把口令放进命令行参数、shell 历史或宿主机 argv）。
bash deploy.sh compose -- exec mysql mysql -uroot -p
```

在密码提示处输入旧口令，登录后在 `mysql>` 提示符执行（只改 `'root'@'localhost'`）：

```sql
ALTER USER 'root'@'localhost' IDENTIFIED BY '<强口令>';
```

执行 `exit` 退出后，再次运行同一命令，在密码提示处输入刚设好的 `<强口令>`，然后执行以下语句改 `'root'@'%'`：

```sql
ALTER USER 'root'@'%' IDENTIFIED BY '<强口令>';
```

第二条报 1396 / Operation ALTER USER failed 说明库里没有 `'root'@'%'`，跳过即可。退出 MySQL 后继续：

```bash
# 2) 编辑 .env：
#    - SPRING_DATASOURCE_PASSWORD 改成上面设的 <强口令>，必须与数据卷里的口令一致
#    - 内置 MinIO：OBS_AK 用 openssl rand -hex 10 生成（20 字符），OBS_SK 用 openssl rand -base64 24 生成；外部云 OBS 按厂商要求填写；均不能是 minioadmin
#    - 启用日志栈时同时填 GRAFANA_ADMIN_PASSWORD（openssl rand -base64 24）
#    - 按本文二节清理旧 studio-service 变量
vi .env

# 3) 拉取/加载 Beta5 镜像并更新（含新增 studio-builder，不再有 studio-service）
bash deploy.sh update

# 4) 重启使编排生效
bash deploy.sh restart

# 5) 验证
bash deploy.sh verify
bash deploy.sh status
```

> 如果先直接执行了 `bash deploy.sh update`：它会在拉取镜像前报 `still uses the default value` 退出，镜像与容器都没有变化；补做上面的 1)、2) 后从 3) 继续即可。若 `.env` 已改成强口令才执行 `update`，`init_database` 会报 `Access denied` 并给出同样两条 `ALTER USER` 命令，按 1) 改完数据卷口令后重跑 `bash deploy.sh update`。

> **沿用旧 `grafana_data` 卷**：`GF_SECURITY_ADMIN_PASSWORD` 只在数据卷首次初始化时生效，把 `GRAFANA_ADMIN_PASSWORD` 改成强口令不会改掉旧卷里的管理员口令（旧卷仍是之前的值，没改过就是 `admin`）。启用了日志栈的环境，在 `deploy` 目录启动新版日志栈后再重置一次：
>
> ```bash
> # L1 单机日志栈
> bash deploy.sh logging
> bash deploy.sh compose --profile logging exec grafana grafana cli admin reset-admin-password
>
> # L2 监控节点：在 deploy 目录启动后，进入 deploy/observability 执行
> bash deploy.sh monitor
> cd observability
> docker compose -p observability-monitor --env-file .env -f docker-compose.monitor.yml exec grafana grafana cli admin reset-admin-password
> ```
>
> 两条重置命令都不带口令参数，执行后按提示输入新口令；口令不进入 shell 历史或宿主机 argv。L2 的 `-p` 取 `.env` 里的 `MONITOR_PROJECT_NAME`，默认 `observability-monitor`。新部署首次创建的 `grafana_data` 卷直接使用 `GRAFANA_ADMIN_PASSWORD`，无需重置；也可以备份后删除旧卷让它重新初始化，但卷内原有的 Grafana 用户、自定义仪表板等数据会一起丢失。

> `deploy.sh update` 会读取新版 `docker-compose.yml`：旧 `studio-service` 服务块已移除，新增 `studio-builder` 服务块。应从 `.env` 清理 `STUDIO_SERVICE_IMAGE`、`SERVICE_PORT`、`JIUWEN_BASE_URL`、`JIUWEN_BUILDER_URL` 以及指向 `studio-service:31113` 的 `MODEL_ROUTER_API`；如需外部模型网关，再以新的外部 HTTPS 地址单独配置 `MODEL_ROUTER_API`。

---

## 四、回滚

回滚到 Beta4 需同时复原服务与变量：

1. `.env` 恢复 `STUDIO_SERVICE_IMAGE`、`MODEL_ROUTER_API`、`JIUWEN_BUILDER_URL`、旧 `AGENT_RUNTIME_ENDPOINT=http://studio-service:31113` 等旧值，删除 `STUDIO_BUILDER_IMAGE` 与 `STORE_DB_*`（如为本次新增）。
2. K8s：`kubectl delete -f studio-builder.yaml`，重新 `kubectl apply` 旧版 `studio-service.yaml`、`studio-manager.yaml`、`studio-runtime.yaml`、`studio-console.yaml`。
3. Compose：先在 MySQL 还在运行时把两个 root 账号的口令改成强口令，并同步 `deploy/.env` 的 `SPRING_DATASOURCE_PASSWORD`，再换回 Beta4 的 `docker-compose.yml` 与镜像 tag 重启：

   ```bash
   # 数据卷里还是 Beta4 的 123456 时，不先改密会让后面的 deploy.sh all 直接拒绝启动；旧口令不是 123456 就换成实际值。
   # exec 经容器内 socket 认证的是 'root'@'localhost'；应用从 3306 连进来用的是 'root'@'%'，两个都要改。
   # 只写 -p，由 mysql 交互提示输入口令（不回显，也不把口令放进命令行参数、shell 历史或宿主机 argv）。
   bash deploy.sh compose -- exec mysql mysql -uroot -p
   ```

   在密码提示处输入旧口令，登录后在 `mysql>` 提示符执行（只改 `'root'@'localhost'`）：

   ```sql
   ALTER USER 'root'@'localhost' IDENTIFIED BY '<强口令>';
   ```

   执行 `exit` 退出后，再次运行 `bash deploy.sh compose -- exec mysql mysql -uroot -p`，这次在密码提示处输入刚设好的 `<强口令>`，然后执行：

   ```sql
   ALTER USER 'root'@'%' IDENTIFIED BY '<强口令>';
   ```

   退出 MySQL 后继续：

   ```bash
   bash deploy.sh stop && bash deploy.sh all
   ```

   Beta5 起该值必填且会拒绝空值与弱口令，所以改密必须在 `stop` 之前做：容器停掉后 `exec` 无从执行。若已经停掉，先 `bash deploy.sh compose -- up -d mysql` 再改。第二次登录输入第 1 条设好的 `<强口令>`：报 1045 是口令填错；报 1396 / Operation ALTER USER failed 说明库里没有 `'root'@'%'`，跳过即可。

> ⚠️ 跨版本回滚属破坏性操作，执行前务必备份数据库与对象存储。

---

## 五、升级自检

| 检查项 | 命令 / 方法 |
|--------|------------|
| builder 已就绪 | `kubectl get pods -l app=studio-builder` 全 `Running`；`curl http://<builder_ip>:31015/v1/health` |
| service 已下线 | `kubectl get deploy studio-service` 应返回 NotFound；console 不再有指向 31113 的健康流量 |
| manager 调用 builder | manager 日志无 `studio-builder:31015` 连接失败；n2l / 提示词优化功能可用 |
| 模型调用 | 默认模式下 `MODEL_CONFIG_STRATEGY=obs` 生效，Runtime/Builder 日志无 `studio-service:31113` 报错且模型调用成功；若配置 `MODEL_ROUTER_API`，确认目标是独立外部网关且网关调用成功 |
| 历史会话 / 工作流 | 升级后对存量 Agent / 工作流做一次对话与执行回归（Beta5 修复了控制器与 LLM 节点历史会话问题） |

如出现 builder / runtime 反复重启，先查 Redis 与 OBS 连通性（Python 服务启动必须连 Redis，不可达会直接失败），再查 `STORE_DB_*` 凭证是否含特殊字符（旧版曾因密码特殊字符导致连接失败）。
