# Installation and Deployment Guide

openJiuwen AgentStudio contains 4 application services, supporting two deployment methods. Choose based on your actual scenario:

## Service Overview

| Service | Tech stack | Default port | In-container log path | Description |
|---------|-----------|-------------|----------------------|-------------|
| studio-console | Nginx + Angular | 80 | `/opt/cloud/wiseagent-nginx/logs/error.log` | Frontend console + API reverse proxy |
| studio-manager | Spring Boot (Java 17) | 31111 | `/opt/cloud/studio-manager/logs/studio-agent-manager.log` | Management plane: Agent/knowledge base/model/tool/MCP management |
| studio-runtime | Python (FastAPI) | 31014 | `/opt/cloud/logs/jiuwen_python.log` | Execution plane: Agent/workflow execution, published calls, LLM/MCP/memory |
| studio-builder | Python (FastAPI) | 31015 | `/opt/cloud/logs/agent-builder/common.log` | Build plane: NL2, Prompt, model tuning |

## External Dependencies

| Dependency | Version | Required | Description |
|-----------|---------|----------|-------------|
| MySQL / GaussDB | 8.0+ | ✅ | Main data storage |
| Redis | 7.x | ✅ | Cache/session/variable storage |
| MinIO / OBS | latest | ✅ | Object storage |
| OpenSearch | 2.x | ❌ | Memory store vector storage; required when enabling memory store |

> Docker Compose orchestration includes built-in MySQL/Redis/MinIO out of the box; K8s deployment requires external instances.

## Workflow Constants

At startup, `studio-runtime` reads workflow timeouts and type defaults from `jiuwen/resource/workflow_constant.yaml`. Set `WORKFLOW_CONSTANT_YAML` to another filename in that directory, such as `workflow_constant_custom.yaml`, and restart the runtime to load it.

- With Docker Compose or Kubernetes, mount the custom file read-only at `/opt/cloud/agent-runtime/app/jiuwen/resource/workflow_constant_custom.yaml` and set `WORKFLOW_CONSTANT_YAML=workflow_constant_custom.yaml` for `studio-runtime`.
- A wheel includes `workflow_constant.yaml`. Place or mount the custom file under `site-packages/jiuwen/resource/` in the Python environment running the service.
- Missing keys and unreadable or invalid configuration fall back to built-in defaults. Both the packaged and built-in defaults for `integer`, `number`, `boolean`, and `array` are `null`. The packaged `object` default is `{}`, and its built-in default is `null`. To preserve the packaged behavior, start with a complete copy of `workflow_constant.yaml` and edit the values you need.

## Single-Agent Skill Tool Execution Mode

After a single agent (ReAct) mounts skills, the model gets three tools: `read_file`, `execute_code`, and `execute_cmd`. `REACT_SKILL_EXEC_MODE` controls where these tools run:

| Value | Behavior |
|-------|----------|
| `local` (default) | Runs on the studio-runtime host; sandbox configuration is not read |
| `sandbox` | Runs inside the sandbox; requires `SECURITY_SANDBOX_SERVER`. If it is not configured, the request fails instead of falling back to local execution |
| `auto` | Uses the sandbox when `SECURITY_SANDBOX_SERVER` is configured, otherwise local |

Sandbox mode notes:

- Each agent uses its own sandbox card (`isolation.prefix` is per agent), separate from the workflow code-node sandbox (`flow_code_sandbox_sys_op`). `SECURITY_SANDBOX_SCOPE=session` does not apply to single-agent skill tools; isolation is always per agent.
- On every request, skill files are uploaded from the local `SKILL_STORAGE_DIR` to `/tmp/agent-studio/react-skills/{agent_id}/` inside the sandbox, and the system prompt uses the in-sandbox paths. If the sandbox is unreachable or an upload fails, the request fails instead of falling back to local execution.
- Inside the sandbox, the working directory of `execute_code` / `execute_cmd` is not the skill directory. Use absolute paths or pass `cwd` explicitly when running skill scripts.
- Restart studio-runtime after changing `REACT_SKILL_EXEC_MODE` or `SECURITY_SANDBOX_*`.

## Choose a Deployment Method

### → [Docker Compose Deployment](./deploy-docker-compose.md)

**Features**: Single-machine deployment, one-click script manages the full lifecycle, orchestration includes built-in MySQL/Redis/MinIO.

---

### → [Kubernetes Deployment](./deploy-k8s.md)

**Features**: Cluster deployment, multi-instance, supports horizontal scaling and rolling updates.
