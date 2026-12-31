#!/usr/bin/env bash
# ============================================================
# openJiuwen AgentStudio 统一部署管理脚本
# 在线部署：IMAGE_SOURCE=ghcr/dockerhub，自动 pull 镜像
# 离线部署：IMAGE_SOURCE=offline，自动 docker load 镜像
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"
ENV_FILE="$SCRIPT_DIR/.env"
# project 名与 docker compose 默认值(目录名)保持一致
PROJECT_NAME="${COMPOSE_PROJECT_NAME:-$(basename "$SCRIPT_DIR")}"

INFRA_SERVICES=(mysql redis minio minio-init)
APP_SERVICES=(studio-manager studio-runtime studio-builder studio-console)
ALL_SERVICES=("${INFRA_SERVICES[@]}" "${APP_SERVICES[@]}")

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info()  { echo -e "${GREEN}[INFO]${NC}  $*"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
log_error() { echo -e "${RED}[ERROR]${NC} $*"; }

# ========================================
# Docker Compose 检测
# ========================================
detect_compose_cmd() {
    if docker compose version &> /dev/null; then
        COMPOSE_CMD=(docker compose)
    elif command -v docker-compose &> /dev/null; then
        COMPOSE_CMD=(docker-compose)
    else
        COMPOSE_CMD=()
    fi
}

# ========================================
# 从 .env 文件读取配置值
# ========================================
get_env_value() {
    local key="$1"
    local default_value="${2:-}"
    local value
    value=$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d'=' -f2- || true)
    value=${value%$'\r'}
    if [ -n "$value" ]; then
        printf "%s" "$value"
    else
        printf "%s" "$default_value"
    fi
}

require_env_value() {
    local key="$1"
    local value
    value=$(get_env_value "$key" "")
    if [ -z "$value" ]; then
        log_error "$key is required in $ENV_FILE"
        exit 1
    fi
}

# 模板里出现过、或被公开文档引用过的默认值，一律视为弱口令。
# deploy/observability/scripts/deploy-monitor.sh 里有一份独立副本（监控节点是单独安装包，不能 source 这里），
# 增删词条时两处一起改。
WEAK_PASSWORDS="123456 12345678 password passw0rd admin minioadmin root changeme"

# 按 Docker Compose 解析 .env 的规则取出值文本：去首尾空白；双引号值只解释 \n \r \t \" \\，
# 其余转义（\q、\' 等）compose 原样保留反斜杠，这里也保留，不能吞掉反斜杠导致口令与容器里的不一致。
# 单引号值原样取到配对的单引号，引号后的内容忽略；无引号值里「空白 + #」起是行内注释。
# 不在这里做 $ 变量插值，$$ 也原样保留，由 strip_secret 按引号类型决定是否还原成 $。
_parse_dotenv_value() {
    local raw="$1" out="" ch next i n
    raw="${raw#"${raw%%[![:space:]]*}"}"
    case "$raw" in
        \"*)
            n=${#raw}
            i=1
            while [ "$i" -lt "$n" ]; do
                ch="${raw:$i:1}"
                if [ "$ch" = "\\" ] && [ $((i + 1)) -lt "$n" ]; then
                    i=$((i + 1))
                    next="${raw:$i:1}"
                    case "$next" in
                        n) out+=$'\n' ;;
                        t) out+=$'\t' ;;
                        r) out+=$'\r' ;;
                        '"') out+='"' ;;
                        '\') out+='\' ;;
                        *) out+="\\$next" ;;
                    esac
                elif [ "$ch" = '"' ]; then
                    break
                else
                    out+="$ch"
                fi
                i=$((i + 1))
            done
            ;;
        \'*)
            n=${#raw}
            i=1
            while [ "$i" -lt "$n" ]; do
                ch="${raw:$i:1}"
                [ "$ch" = "'" ] && break
                out+="$ch"
                i=$((i + 1))
            done
            ;;
        *)
            out=$(printf '%s' "$raw" | sed -E 's/[[:space:]]+#.*$//')
            out="${out%"${out##*[![:space:]]}"}"
            ;;
    esac
    printf "%s" "$out"
}

# 脚本拿到的必须和 compose 传给容器的同一个口令：单引号值 compose 不插值、$$ 也是字面量；
# 无引号与双引号值里 $$ 是 compose 的转义，落成单个 $。未转义的 $VAR 由
# require_no_compose_interpolation 拒绝。大小写不动：口令本身大小写敏感。
strip_secret() {
    local raw="$1" value
    raw="${raw#"${raw%%[![:space:]]*}"}"
    value=$(_parse_dotenv_value "$raw")
    case "$raw" in
        \'*) ;;
        *) value=${value//\$\$/\$} ;;
    esac
    printf "%s" "$value"
}

# 仅用于弱口令比对：转小写后再去掉引号内的首尾空白（" ADMIN " 与 admin 视为同一个），
# 不改 strip_secret 的结果：传参用的口令要保留引号内真实空格。
normalize_secret() {
    local value
    value=$(strip_secret "$1" | tr "[:upper:]" "[:lower:]")
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf "%s" "$value"
}

# compose 会对无引号与双引号值里的 $VAR / ${VAR} 做插值，脚本不解析这些引用。口令里出现
# 未转义的 $ 时，脚本拿到的原文与容器实际生效的值不同：要么直接拒绝，要么写 $$ 转义成
# 字面量 $（strip_secret 会还原成单个 $）。单引号值 compose 不插值，原样放行。
require_no_compose_interpolation() {
    local key="$1" raw value i n ch unsafe=0 double_quoted=0
    raw=$(get_env_value "$key" "")
    raw="${raw#"${raw%%[![:space:]]*}"}"
    case "$raw" in
        \'*) return 0 ;;
        \"*) double_quoted=1 ;;
    esac
    value=$(_parse_dotenv_value "$raw")
    n=${#value}
    i=0
    while [ "$i" -lt "$n" ]; do
        ch="${value:$i:1}"
        # 双引号里的反斜杠+$ 既可能是转义 $，也可能原样保留反斜杠，各版本 compose 处理不一，直接拒绝。
        # 逐字符判断，不靠 glob：解析后的值里已知转义已被处理，这里看到的反斜杠是 compose 会保留的那种
        if [ "$double_quoted" = "1" ] && [ "$ch" = '\' ] && [ "${value:$((i + 1)):1}" = '$' ]; then
            unsafe=1
            break
        fi
        if [ "$ch" = '$' ]; then
            if [ "${value:$((i + 1)):1}" = '$' ]; then
                i=$((i + 2))
                continue
            fi
            unsafe=2
            break
        fi
        i=$((i + 1))
    done
    if [ "$unsafe" = "1" ]; then
        log_error "$key contains a backslash before a dollar sign inside a double-quoted value in $ENV_FILE"
        log_error "use '\$\$' for a literal dollar sign, wrap the value in single quotes, or generate another password"
        exit 1
    fi
    if [ "$unsafe" = "2" ]; then
        log_error "$key contains an unescaped '\$' in $ENV_FILE: docker compose would expand it as a variable"
        log_error "write '\$\$' if the password really contains a dollar sign, or generate another one"
        exit 1
    fi
}

# Docker Compose 的取值优先级是已导出的 shell 环境变量高于 --env-file：环境里残留
# OBS_SK=minioadmin 时，.env 写成强口令也没用，compose 给容器的是环境里的值。
# 校验与传参都要用实际生效的那个值。deploy.sh 自身不给这些口令变量赋值，
# ${!key+x} 为真就说明是调用方导出的。
secret_from_shell() {
    local key="$1"
    [ -n "${!key+x}" ]
}

# 实际生效的口令：shell 环境里原样使用（compose 不会再剥引号、注释或还原 $$）；
# 否则按 .env 文本解析。
effective_secret() {
    local key="$1"
    if secret_from_shell "$key"; then
        printf "%s" "${!key}"
    else
        strip_secret "$(get_env_value "$key" "")"
    fi
}

# 仅用于弱口令比对的归一化：转小写、去首尾空白，不动引号与注释。
normalize_plain_secret() {
    local value
    value=$(printf "%s" "$1" | tr "[:upper:]" "[:lower:]")
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf "%s" "$value"
}

secret_generation_command() {
    case "$1" in
        OBS_AK) printf 'openssl rand -hex 10' ;;
        *) printf 'openssl rand -base64 24' ;;
    esac
}

require_strong_env_value() {
    local key="$1"
    local value weak hint
    hint=$(secret_generation_command "$key")
    if secret_from_shell "$key"; then
        value=$(normalize_plain_secret "${!key}")
        if [ -z "$value" ]; then
            log_error "$key is set but empty in the shell environment, which overrides $ENV_FILE"
            log_error "unset it so the value in $ENV_FILE takes effect: unset $key"
            exit 1
        fi
    else
        require_no_compose_interpolation "$key"
        value=$(normalize_secret "$(get_env_value "$key" "")")
        if [ -z "$value" ]; then
            log_error "$key is required in $ENV_FILE"
            log_error "generate one with: $hint"
            exit 1
        fi
    fi
    for weak in $WEAK_PASSWORDS; do
        if [ "$value" = "$weak" ]; then
            if secret_from_shell "$key"; then
                log_error "$key is '$weak' in the shell environment, which overrides $ENV_FILE"
                log_error "unset it so the value in $ENV_FILE takes effect: unset $key"
            else
                log_error "$key still uses the default value '$weak' in $ENV_FILE"
                log_error "generate a real one with: $hint"
            fi
            exit 1
        fi
    done
}

# MinIO 限制 access key 3~20 字符、secret key 8~40 字符；越界要到容器启动才报
# 「Invalid credentials」，提前在这里按闭区间校验。只用于内置 MinIO，见下
require_secret_length() {
    local key="$1" min="$2" max="$3" value hint
    value=$(effective_secret "$key")
    if [ "${#value}" -ge "$min" ] && [ "${#value}" -le "$max" ]; then
        return 0
    fi
    if secret_from_shell "$key"; then
        log_error "$key in the shell environment must be $min-$max characters (overrides $ENV_FILE)"
        log_error "unset it so the value in $ENV_FILE takes effect: unset $key"
    else
        log_error "$key must be $min-$max characters in $ENV_FILE (got ${#value})"
        hint=$(secret_generation_command "$key")
        log_error "generate one with: $hint"
    fi
    exit 1
}

# 内置 MinIO 的长度限制不能套到云 OBS：阿里云 OSS / 腾讯云 COS 的 AK 可超过 20 字符，
# 其规则由厂商决定。OBS_URL 留空时 Compose 默认连内置 http://minio:9000，按主机名精确判断
is_builtin_minio_endpoint() {
    local url="${1:-}" authority host
    if [ -z "$url" ]; then
        return 0
    fi
    url="${url#*://}"
    authority="${url%%[/?#]*}"
    authority="${authority##*@}"
    host="${authority%%:*}"
    host=$(printf '%s' "$host" | tr '[:upper:]' '[:lower:]')
    [ "$host" = "minio" ]
}

# ========================================
# 镜像来源解析（在线/离线统一入口）
# ========================================
prepare_compose_env() {
    local image_source image_tag
    image_source=$(get_env_value IMAGE_SOURCE ghcr)
    image_tag=$(get_env_value IMAGE_TAG latest)

    case "$image_source" in
        ghcr|github)
            local ghcr_repo
            ghcr_repo=$(get_env_value GHCR_IMAGE_REPOSITORY "")
            require_env_value GHCR_IMAGE_REPOSITORY
            export STUDIO_CONSOLE_IMAGE="${ghcr_repo}/studio-console:${image_tag}"
            export STUDIO_MANAGER_IMAGE="${ghcr_repo}/studio-manager:${image_tag}"
            export STUDIO_RUNTIME_IMAGE="${ghcr_repo}/studio-runtime:${image_tag}"
            export STUDIO_BUILDER_IMAGE="${ghcr_repo}/studio-builder:${image_tag}"
            export APP_PULL_POLICY="always"
            ;;
        dockerhub|docker)
            local dockerhub_repo
            dockerhub_repo=$(get_env_value DOCKERHUB_IMAGE_REPOSITORY "")
            require_env_value DOCKERHUB_IMAGE_REPOSITORY
            export STUDIO_CONSOLE_IMAGE="${dockerhub_repo}:studio-console-${image_tag}"
            export STUDIO_MANAGER_IMAGE="${dockerhub_repo}:studio-manager-${image_tag}"
            export STUDIO_RUNTIME_IMAGE="${dockerhub_repo}:studio-runtime-${image_tag}"
            export STUDIO_BUILDER_IMAGE="${dockerhub_repo}:studio-builder-${image_tag}"
            export APP_PULL_POLICY="always"
            ;;
        offline)
            # 离线部署：镜像通过 docker load 加载，STUDIO_*_IMAGE 在 .env 中已指定
            require_env_value STUDIO_CONSOLE_IMAGE
            require_env_value STUDIO_MANAGER_IMAGE
            require_env_value STUDIO_RUNTIME_IMAGE
            require_env_value STUDIO_BUILDER_IMAGE
            export STUDIO_CONSOLE_IMAGE="$(get_env_value STUDIO_CONSOLE_IMAGE)"
            export STUDIO_MANAGER_IMAGE="$(get_env_value STUDIO_MANAGER_IMAGE)"
            export STUDIO_RUNTIME_IMAGE="$(get_env_value STUDIO_RUNTIME_IMAGE)"
            export STUDIO_BUILDER_IMAGE="$(get_env_value STUDIO_BUILDER_IMAGE)"
            export APP_PULL_POLICY="never"
            ;;
        custom)
            require_env_value STUDIO_CONSOLE_IMAGE
            require_env_value STUDIO_MANAGER_IMAGE
            require_env_value STUDIO_RUNTIME_IMAGE
            require_env_value STUDIO_BUILDER_IMAGE
            export STUDIO_CONSOLE_IMAGE="$(get_env_value STUDIO_CONSOLE_IMAGE)"
            export STUDIO_MANAGER_IMAGE="$(get_env_value STUDIO_MANAGER_IMAGE)"
            export STUDIO_RUNTIME_IMAGE="$(get_env_value STUDIO_RUNTIME_IMAGE)"
            export STUDIO_BUILDER_IMAGE="$(get_env_value STUDIO_BUILDER_IMAGE)"
            export APP_PULL_POLICY="$(get_env_value APP_PULL_POLICY 'if_not_present')"
            ;;
        *)
            log_error "Unsupported IMAGE_SOURCE '$image_source'. Use ghcr, dockerhub, offline, or custom."
            exit 1
            ;;
    esac

    # Grafana 是项目构建的定制镜像。优先使用显式地址；否则复用 GHCR 仓库前缀。
    # 非日志命令也需要给 Compose 一个合法值，但 start_logging 会严格校验来源。
    local grafana_image grafana_tag grafana_repo
    grafana_image=$(get_env_value GRAFANA_IMAGE "")
    grafana_tag=$(get_env_value GRAFANA_IMAGE_TAG "11.3.0-0.29.0")
    grafana_repo=$(get_env_value GHCR_IMAGE_REPOSITORY "")
    if [ -n "$grafana_image" ]; then
        export GRAFANA_IMAGE="$grafana_image"
    elif [ -n "$grafana_repo" ]; then
        export GRAFANA_IMAGE="${grafana_repo}/grafana-victorialogs:${grafana_tag}"
    else
        export GRAFANA_IMAGE="grafana-victorialogs:${grafana_tag}"
    fi
}

validate_logging_image_source() {
    if [ -z "$(get_env_value GRAFANA_IMAGE '')" ] && [ -z "$(get_env_value GHCR_IMAGE_REPOSITORY '')" ]; then
        log_error "Logging requires GRAFANA_IMAGE or GHCR_IMAGE_REPOSITORY in $ENV_FILE"
        exit 1
    fi
}

# ========================================
# Docker Compose 封装
# ========================================
compose() {
    prepare_compose_env
    "${COMPOSE_CMD[@]}" --project-name "$PROJECT_NAME" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

# ========================================
# 前置检查
# ========================================
check_docker_prerequisites() {
    log_info "Checking Docker prerequisites..."
    local missing=0

    if ! command -v docker &> /dev/null; then
        log_error "Docker is not installed"
        missing=1
    fi

    detect_compose_cmd
    if [ ${#COMPOSE_CMD[@]} -eq 0 ]; then
        log_error "Docker Compose is not installed"
        missing=1
    fi

    if ! docker info &> /dev/null; then
        log_error "Docker daemon is not running"
        missing=1
    fi

    if [ ! -f "$ENV_FILE" ]; then
        if [ -f "$SCRIPT_DIR/.env.template" ]; then
            log_info ".env not found, creating from template..."
            cp "$SCRIPT_DIR/.env.template" "$ENV_FILE"
            log_info "Created $ENV_FILE with defaults (built-in infrastructure, IMAGE_SOURCE=ghcr)"
            log_warn "If using private registry or external infrastructure, edit .env first: vi $ENV_FILE"
        else
            log_error ".env not found and no .env.template available"
            missing=1
        fi
    fi

    if [ $missing -eq 1 ]; then
        exit 1
    fi

    log_info "Docker prerequisites satisfied"
}

check_runtime_prerequisites() {
    check_docker_prerequisites
    local missing=0

    # 这两项口令会随模板被复制到每一台快速部署的机器上，弱口令直接拒绝启动
    require_strong_env_value SPRING_DATASOURCE_PASSWORD
    require_strong_env_value OBS_AK
    require_strong_env_value OBS_SK
    if is_builtin_minio_endpoint "$(effective_secret OBS_URL)"; then
        require_secret_length OBS_AK 3 20
        require_secret_length OBS_SK 8 40
    fi

    if [ ! -f "$SCRIPT_DIR/config/nginx.conf" ]; then
        log_error "nginx config not found at $SCRIPT_DIR/config/nginx.conf"
        missing=1
    fi

    if [ ! -f "$SCRIPT_DIR/init.sql" ]; then
        log_error "init.sql not found at $SCRIPT_DIR/init.sql"
        missing=1
    fi

    if [ $missing -eq 1 ]; then
        exit 1
    fi

    log_info "Runtime prerequisites satisfied"
}

check_image_prerequisites() {
    local image_source
    image_source=$(get_env_value IMAGE_SOURCE ghcr)
    if [ "$image_source" != "offline" ]; then
        return 0  # 在线模式 pull 镜像，无需本地文件
    fi

    if [ ! -d "$SCRIPT_DIR/images" ]; then
        log_error "images/ directory not found (required for IMAGE_SOURCE=offline)"
        exit 1
    fi
    local count
    count=$(find "$SCRIPT_DIR/images" -maxdepth 1 -name '*.tar' 2>/dev/null | wc -l)
    if [ "$count" -eq 0 ]; then
        log_error "No .tar files found in images/ directory"
        exit 1
    fi
}

check_curl_prerequisite() {
    if ! command -v curl &> /dev/null; then
        log_warn "curl is not installed, skipping HTTP verification"
        return 1
    fi
    return 0
}

# ========================================
# 镜像加载（离线模式）
# ========================================
load_images() {
    local image_dir="$SCRIPT_DIR/images"
    if [ ! -d "$image_dir" ]; then
        log_warn "images/ directory not found, skipping image load"
        return 0
    fi

    local tar_files
    mapfile -t tar_files < <(find "$image_dir" -maxdepth 1 -name '*.tar' 2>/dev/null | sort)
    if [ ${#tar_files[@]} -eq 0 ] || [ ! -f "${tar_files[0]:-}" ]; then
        log_warn "No .tar files found in images/, skipping image load"
        return 0
    fi

    local count=0
    for tar_file in "${tar_files[@]}"; do
        [ -z "$tar_file" ] && continue
        log_info "Loading image: $(basename "$tar_file")"
        docker load -i "$tar_file"
        count=$((count + 1))
    done
    log_info "Loaded ${count} application images"
}

load_dep_images() {
    local dep_dir="$SCRIPT_DIR/dep-images"
    if [ ! -d "$dep_dir" ]; then
        log_warn "dep-images/ directory not found, skipping dependency image load"
        return 0
    fi

    local tar_files
    mapfile -t tar_files < <(find "$dep_dir" -maxdepth 1 -name '*.tar' 2>/dev/null | sort)
    if [ ${#tar_files[@]} -eq 0 ] || [ ! -f "${tar_files[0]:-}" ]; then
        log_warn "No .tar files found in dep-images/, skipping"
        return 0
    fi

    local count=0
    for tar_file in "${tar_files[@]}"; do
        [ -z "$tar_file" ] && continue
        log_info "Loading dependency image: $(basename "$tar_file")"
        docker load -i "$tar_file"
        count=$((count + 1))
    done
    log_info "Loaded ${count} dependency images"
}

# ========================================
# 镜像准备（统一入口：pull 或 load）
# ========================================
prepare_images() {
    local image_source
    image_source=$(get_env_value IMAGE_SOURCE ghcr)

    case "$image_source" in
        ghcr|github|dockerhub|docker)
            login_registries
            compose pull
            ;;
        offline)
            load_dep_images
            load_images
            ;;
        custom)
            log_info "Using custom images, skipping pull/load"
            ;;
    esac
}

# ========================================
# 镜像仓库登录
# ========================================
login_registries() {
    local ghcr_username ghcr_token dockerhub_username dockerhub_token
    ghcr_username=$(get_env_value GHCR_USERNAME "")
    ghcr_token=$(get_env_value GHCR_TOKEN "")
    dockerhub_username=$(get_env_value DOCKERHUB_USERNAME "")
    dockerhub_token=$(get_env_value DOCKERHUB_TOKEN "")

    if [ -n "$ghcr_username" ] && [ -n "$ghcr_token" ]; then
        log_info "Logging in to GHCR..."
        echo "$ghcr_token" | docker login ghcr.io -u "$ghcr_username" --password-stdin
    fi

    if [ -n "$dockerhub_username" ] && [ -n "$dockerhub_token" ]; then
        log_info "Logging in to Docker Hub..."
        echo "$dockerhub_token" | docker login -u "$dockerhub_username" --password-stdin
    fi
}

# ========================================
# 容器健康检查
# ========================================
container_is_ready() {
    local service="$1"
    local container_id state health exit_code

    # -a: 包含已停止/已退出的容器，否则一次性容器（如 minio-init）执行完毕后无法被检测到
    container_id=$(compose ps -a -q "$service" 2>/dev/null || true)
    if [ -z "$container_id" ]; then
        return 1
    fi

    # 先看容器本身状态：配了 healthcheck 的容器退出后，State.Health.Status 可能还停在
    # starting/unhealthy，按它判断会漏掉 exited，带健康检查的 minio / grafana 守卫失败时又等满超时
    state=$(docker inspect --format '{{.State.Status}}' "$container_id" 2>/dev/null || true)
    exit_code=$(docker inspect --format '{{.State.ExitCode}}' "$container_id" 2>/dev/null || true)

    case "$state" in
        exited)
            # 退出码 0 是正常结束（一次性容器如 minio-init 成功）；非 0 单独用 2 返回，
            # 让 wait_for_services 立即失败并打印该服务的日志，不再空等到超时
            if [ "$exit_code" = "0" ]; then
                return 0
            fi
            return 2
            ;;
        created)
            # 容器已创建但未启动（一次性容器如 minio-init 可能因 depends_on
            # 条件未满足或重入时跳过 compose up 而停留在此状态）。
            # 通过 compose up -d 重新启动，让 compose 评估依赖并启动。
            compose up -d "$service" 2>/dev/null || true
            return 1
            ;;
    esac

    if [ "$state" != "running" ]; then
        return 1
    fi
    # 运行中的容器配了 healthcheck 就以 Health.Status 为准；没配才凭 running 判就绪
    health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container_id" 2>/dev/null || true)
    if [ -n "$health" ]; then
        if [ "$health" = "healthy" ]; then
            return 0
        fi
        return 1
    fi
    return 0
}

# ========================================
# 等待服务就绪
# ========================================
wait_for_services() {
    local timeout="${WAIT_TIMEOUT_SECONDS:-300}"
    local interval="${WAIT_INTERVAL_SECONDS:-5}"
    local deadline=$((SECONDS + timeout))
    local services=("$@")

    log_info "Waiting for services to become healthy: ${services[*]}"
    while [ $SECONDS -lt $deadline ]; do
        local pending=()
        local failed=()
        local service rc
        for service in "${services[@]}"; do
            rc=0
            container_is_ready "$service" || rc=$?
            case "$rc" in
                0) ;;
                2) failed+=("$service") ;;
                *) pending+=("$service") ;;
            esac
        done

        if [ ${#failed[@]} -gt 0 ]; then
            log_error "Services exited with a non-zero status: ${failed[*]}"
            for service in "${failed[@]}"; do
                log_error "----- logs: $service -----"
                compose logs --tail=50 "$service" || true
            done
            compose ps || true
            return 1
        fi

        if [ ${#pending[@]} -eq 0 ]; then
            log_info "All services are healthy"
            return 0
        fi

        log_info "Waiting for: ${pending[*]}"
        sleep "$interval"
    done

    log_error "Timed out waiting for services: ${services[*]}"
    compose ps
    return 1
}

# ========================================
# 健康验证（非阻塞，失败仅 warn）
# ========================================
verify_deployment() {
    if ! check_curl_prerequisite; then
        return 0
    fi

    local console_port manager_port runtime_port builder_port
    console_port=$(get_env_value CONSOLE_PORT 80)
    manager_port=$(get_env_value MANAGER_PORT 31111)
    runtime_port=$(get_env_value RUNTIME_PORT 31014)
    builder_port=$(get_env_value BUILDER_PORT 31015)

    log_info "Verifying HTTP endpoints..."

    # Frontend
    local code
    code=$(curl -sS -o /dev/null -w "%{http_code}" --max-time 10 "http://localhost:${console_port}/openjiuwen/" 2>/dev/null || echo "000")
    if [ "$code" = "200" ] || [ "$code" = "301" ] || [ "$code" = "302" ]; then
        log_info "Frontend ✓ (HTTP ${code})"
    else
        log_warn "Frontend not ready (HTTP ${code})"
    fi

    # studio-manager
    code=$(curl -sS -o /dev/null -w "%{http_code}" --max-time 10 "http://localhost:${manager_port}/health" 2>/dev/null || echo "000")
    if [ "$code" = "200" ]; then
        log_info "studio-manager /health ✓"
    else
        log_warn "studio-manager /health not ready (HTTP ${code})"
    fi

    # studio-runtime
    code=$(curl -sS -o /dev/null -w "%{http_code}" --max-time 10 "http://localhost:${runtime_port}/v1/health" 2>/dev/null || echo "000")
    if [ "$code" = "200" ]; then
        log_info "studio-runtime /v1/health ✓"
    else
        log_warn "studio-runtime /v1/health not ready (HTTP ${code})"
    fi

    # studio-builder
    code=$(curl -sS -o /dev/null -w "%{http_code}" --max-time 10 "http://localhost:${builder_port}/v1/health" 2>/dev/null || echo "000")
    if [ "$code" = "200" ]; then
        log_info "studio-builder /v1/health ✓"
    else
        log_warn "studio-builder /v1/health not ready (HTTP ${code})"
    fi
}

# ========================================
# 数据库初始化
# ========================================
init_database() {
    log_info "Initializing database and object storage..."
    cd "$SCRIPT_DIR"

    # 启动 infra 服务（如果尚未运行）
    local mysql_running=false
    if compose ps -q mysql 2>/dev/null | grep -q .; then
        mysql_running=true
    fi

    if [ "$mysql_running" = false ]; then
        compose up -d "${INFRA_SERVICES[@]}"
        wait_for_services "${INFRA_SERVICES[@]}"
    else
        # mysql 已在运行，但 minio-init 可能处于 Created 状态（depends_on 时序或
        # 前次 compose up 未等到 minio healthy 即返回）。显式 up 确保桶初始化执行。
        compose up -d minio-init
        wait_for_services minio-init
    fi

    # 执行 init.sql。口令只走环境变量：MYSQL_PWD 设在 compose 进程自己的环境里，再由无值的
    # `-e MYSQL_PWD` 传进容器。写成 `-e MYSQL_PWD="$db_password"` 会让宿主机上 docker compose exec
    # 的 argv 带明文口令（初始化期间 ps 可见），拼进 sh -c 还会被引号/分号破坏并出现在容器进程列表里
    log_info "Executing init.sql..."
    local db_password db_err other_err
    # 用 compose 实际交给 MySQL 的口令：shell 环境里导出过就用环境里的，否则按 .env 文本解析
    # （写成 "Xk9..." 时 compose 会剥引号，不剥就连库 Access denied，还会把排查引向「口令不一致」）
    db_password=$(effective_secret SPRING_DATASOURCE_PASSWORD)
    if ! db_err=$(MYSQL_PWD="$db_password" compose exec -T -e MYSQL_PWD mysql \
        sh -c "mysql -uroot < /docker-entrypoint-initdb.d/init.sql" 2>&1); then
        if printf "%s" "$db_err" | grep -q "Access denied"; then
            log_error "MySQL 拒绝了口令：数据卷里的 root 口令与 SPRING_DATASOURCE_PASSWORD 不一致"
            log_error "已经初始化过的数据卷不会跟着 .env 改口令。exec 走容器内 socket，认证的是"
            log_error "'root'@'localhost'，应用从 3306 连进来用的是 'root'@'%'，两个账号都要改："
            log_error "  1) bash deploy.sh compose -- exec mysql mysql -uroot -p"
            log_error "     在密码提示处输入旧口令，登录后执行：ALTER USER 'root'@'localhost' IDENTIFIED BY '<新口令>';"
            log_error "  2) 再执行同一命令登录（密码提示处输入刚设好的新口令），执行：ALTER USER 'root'@'%' IDENTIFIED BY '<新口令>';"
            log_error "交互式 -p 不回显、不把口令留在 shell 历史或宿主机 argv；第 2 步报 1045 说明新旧口令填错；"
            log_error "报 1396/Operation ALTER USER failed 说明库里没有 'root'@'%'，可跳过；"
            log_error "或备份后只删除 MySQL 数据卷重建（会丢失数据库数据，MinIO、Grafana、日志卷不受影响）："
            log_error "  bash deploy.sh compose rm -sf mysql && docker volume rm ${PROJECT_NAME}_mysql_data"
            log_error "  然后重跑 bash deploy.sh update（或 infra/start）；不要用 docker compose down -v，它会删掉项目全部数据卷"
            exit 1
        fi
        # 重复执行 init.sql 只有「对象已存在」类是幂等的，就三个错误码：1050 表已存在、
        # 1060 列重复、1062 键值重复。1051 Unknown table、1064 语法错误、1410 GRANT 建不了
        # 用户都不幂等；compose exec 自身失败没有 ERROR 码，同样走 else 退出。
        # mysql:8.0 官方镜像默认 MYSQL_ROOT_HOST=% 会建好 'root'@'%'，init.sql 里的 GRANT
        # 指向已有账号；换成不建该账号的镜像时 1410 会在这里报出来，而不是被当成幂等吞掉
        other_err=$(printf "%s" "$db_err" | grep -Eo "ERROR [0-9]{4}" | grep -Ev "ERROR (1050|1060|1062)" || true)
        if [ -z "$other_err" ] && printf "%s" "$db_err" | grep -Eq "ERROR (1050|1060|1062)"; then
            log_warn "init.sql 已执行过（对象已存在），跳过：$(printf "%s" "$db_err" | tail -n 1)"
        else
            log_error "init.sql 执行失败：$(printf "%s" "$db_err" | tail -n 1)"
            exit 1
        fi
    fi

    # MinIO 桶由 minio-init 在 compose up 时自动创建（mc mb --ignore-existing）
    log_info "Database and object storage initialized"
}

# ========================================
# 启动基础设施
# ========================================
start_infra() {
    log_info "Starting infrastructure services..."
    cd "$SCRIPT_DIR"

    local image_source
    image_source=$(get_env_value IMAGE_SOURCE ghcr)
    if [ "$image_source" = "offline" ]; then
        load_dep_images
    fi

    init_database

    log_info "============================================"
    log_info " Infrastructure started successfully!"
    log_info "============================================"
    local host_ip
    host_ip=$(hostname -I 2>/dev/null | awk '{print $1}' || echo "127.0.0.1")
    local db_port redis_ext_port minio_api_port minio_console_port
    db_port=$(get_env_value DB_PORT 3306)
    redis_ext_port=$(get_env_value REDIS_EXTERNAL_PORT 6379)
    minio_api_port=$(get_env_value MINIO_API_PORT 9000)
    minio_console_port=$(get_env_value MINIO_CONSOLE_PORT 9001)
    log_info ""
    log_info "  MySQL    : ${host_ip}:${db_port}"
    log_info "  Redis    : ${host_ip}:${redis_ext_port}"
    log_info "  MinIO    : http://${host_ip}:${minio_api_port}"
    log_info "  Console  : http://${host_ip}:${minio_console_port}"
    log_info ""
    log_info "  Next     : $0 start"
    log_info "============================================"
}

# ========================================
# 启动所有服务
# ========================================
start_services() {
    log_info "Starting all services..."
    cd "$SCRIPT_DIR"

    local image_source
    image_source=$(get_env_value IMAGE_SOURCE ghcr)
    if [ "$image_source" = "offline" ]; then
        load_images
    fi

    init_database
    compose up -d "${APP_SERVICES[@]}"
    wait_for_services "${ALL_SERVICES[@]}"
    verify_deployment

    log_info "============================================"
    log_info " Services started successfully!"
    log_info "============================================"
    local console_port manager_port runtime_port builder_port host_ip
    console_port=$(get_env_value CONSOLE_PORT 80)
    manager_port=$(get_env_value MANAGER_PORT 31111)
    runtime_port=$(get_env_value RUNTIME_PORT 31014)
    builder_port=$(get_env_value BUILDER_PORT 31015)
    host_ip=$(hostname -I 2>/dev/null | awk '{print $1}' || echo "127.0.0.1")
    log_info ""
    log_info "  Frontend : http://${host_ip}:${console_port}/openjiuwen/"
    log_info "  Manager  : http://${host_ip}:${manager_port}/health"
    log_info "  Runtime  : http://${host_ip}:${runtime_port}/v1/health"
    log_info "  Builder  : http://${host_ip}:${builder_port}/v1/health"
    log_info ""
    log_info "  Stop     : $0 stop"
    log_info "  Logs     : $0 logs [service]"
    log_info "============================================"
}

# ========================================
# 停止服务
# ========================================
stop_services() {
    log_info "Stopping all services..."
    cd "$SCRIPT_DIR"
    compose down --remove-orphans
    log_info "All services stopped"
}

stop_infra() {
    log_info "Stopping infrastructure services..."
    cd "$SCRIPT_DIR"
    compose stop mysql redis minio minio-init
    log_info "Infrastructure services stopped"
}

stop_all() {
    stop_services
}

# ========================================
# 重启应用服务
# ========================================
restart_services() {
    log_info "Restarting application services..."
    cd "$SCRIPT_DIR"
    compose restart "${APP_SERVICES[@]}"
    wait_for_services "${ALL_SERVICES[@]}"
    verify_deployment
    log_info "Services restarted"
}

# ========================================
# 用本地已有镜像重建容器（不 pull）
# 适用：docker build + docker tag 之后，切换到新镜像（restart 不会换镜像，update 会 pull 覆盖本地）
# ========================================
recreate_services() {
    cd "$SCRIPT_DIR"
    local services=()
    if [ $# -ge 1 ]; then
        services=("$@")
    else
        services=("${APP_SERVICES[@]}")
    fi
    log_info "Recreating from LOCAL images (no pull): ${services[*]}"
    # prepare_compose_env 设 STUDIO_*_IMAGE（compose 文件依赖），但 ghcr/dockerhub 模式会
    # 同时把 APP_PULL_POLICY 设成 always——这里强制改回 if_not_present，避免 up 时 pull
    # 覆盖本地刚 build/retag 的新镜像。故不走 compose()（它会再次 prepare 覆盖回来）。
    prepare_compose_env
    export APP_PULL_POLICY=if_not_present
    "${COMPOSE_CMD[@]}" --project-name "$PROJECT_NAME" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
        up -d --force-recreate "${services[@]}"
    wait_for_services "${services[@]}"
    verify_deployment
    log_info "Services recreated"
}

# ========================================
# 使用 docker/build.sh 最近一次构建的本地镜像
# ========================================
deploy_local_build() {
    local build_info="$SCRIPT_DIR/../docker/.last-build.env"
    if [ ! -f "$build_info" ]; then
        log_error "Local build metadata not found: $build_info"
        log_error "Run: bash docker/build.sh"
        exit 1
    fi

    local services=()
    local explicit_services=false
    if [ $# -gt 0 ]; then
        services=("$@")
        explicit_services=true
    else
        services=("${APP_SERVICES[@]}")
    fi

    # 先提供完整 Compose 镜像变量，再用本次本地构建覆盖对应服务。
    prepare_compose_env
    # 文件由 docker/build.sh 生成，只包含受控的 KEY=VALUE 镜像信息。
    # shellcheck disable=SC1090
    source "$build_info"
    export STUDIO_CONSOLE_IMAGE STUDIO_MANAGER_IMAGE STUDIO_RUNTIME_IMAGE STUDIO_BUILDER_IMAGE
    export GRAFANA_IMAGE="${GRAFANA_IMAGE:-grafana-victorialogs:11.3.0-0.29.0}"
    export APP_PULL_POLICY=never

    local service image key
    for service in "${services[@]}"; do
        case "$service" in
            studio-console) key=STUDIO_CONSOLE_IMAGE; image="$STUDIO_CONSOLE_IMAGE" ;;
            studio-manager) key=STUDIO_MANAGER_IMAGE; image="$STUDIO_MANAGER_IMAGE" ;;
            studio-runtime) key=STUDIO_RUNTIME_IMAGE; image="$STUDIO_RUNTIME_IMAGE" ;;
            studio-builder) key=STUDIO_BUILDER_IMAGE; image="$STUDIO_BUILDER_IMAGE" ;;
            *) log_error "Unsupported local application service: $service"; exit 1 ;;
        esac
        if ! grep -q "^${key}=" "$build_info"; then
            log_error "$service was not part of the latest local build"
            log_error "Build it first: bash docker/build.sh"
            exit 1
        fi
        if ! docker image inspect "$image" >/dev/null 2>&1; then
            log_error "Local image not found: $image"
            log_error "Run a complete build first: bash docker/build.sh"
            exit 1
        fi
    done

    log_info "Deploying local build (${BUILD_PLATFORM:-unknown}): ${services[*]}"
    cd "$SCRIPT_DIR"
    local up_args=(up -d --force-recreate)
    if [ "$explicit_services" = true ]; then
        # 单服务/指定服务更新只替换目标容器，保持其依赖和其他业务容器原状。
        up_args+=(--no-deps)
    fi
    "${COMPOSE_CMD[@]}" --project-name "$PROJECT_NAME" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
        "${up_args[@]}" "${services[@]}"
    wait_for_services "${services[@]}"
    verify_deployment
    log_info "Local build deployed successfully"
}

# ========================================
# 更新服务
# ========================================
update_services() {
    log_info "Updating services..."
    cd "$SCRIPT_DIR"

    local image_source
    image_source=$(get_env_value IMAGE_SOURCE ghcr)
    if [ "$image_source" = "offline" ]; then
        load_images
    else
        login_registries
        compose pull
    fi

    init_database
    compose up -d --force-recreate "${APP_SERVICES[@]}"
    wait_for_services "${ALL_SERVICES[@]}"
    verify_deployment
    log_info "Services updated successfully"
}

# ========================================
# 清理
# ========================================
clean_all() {
    local mode="${1:-data}"
    local down_flags="-v --remove-orphans"

    if [ "$mode" = "images" ] || [ "$mode" = "all" ]; then
        down_flags="$down_flags --rmi all"
    elif [ "$mode" != "data" ]; then
        log_error "Unknown clean target '$mode'. Usage: $0 clean [data|images|all]"
        exit 1
    fi

    log_warn "============================================================"
    log_warn " This will remove project '$PROJECT_NAME' resources (IRREVERSIBLE):"
    log_warn "   - Containers / Networks / Volumes (data will be lost)"
    if [ "$mode" = "images" ] || [ "$mode" = "all" ]; then
        log_warn "   - Images (need to re-pull/re-load on next deploy)"
    else
        log_warn "   - Images preserved by default"
    fi
    log_warn "============================================================"

    if [ "${FORCE_CLEAN:-}" != "yes" ]; then
        local confirm=""
        if ! read -r -p "Type YES to confirm: " confirm; then
            log_warn "Non-interactive or read failed, cancelled. Set FORCE_CLEAN=yes to skip."
            return 0
        fi
        if [ "$confirm" != "YES" ]; then
            log_info "Cancelled, nothing was deleted"
            return 0
        fi
    fi

    log_info "Removing containers, networks and volumes..."
    cd "$SCRIPT_DIR"
    compose down $down_flags

    log_info "Cleanup complete"
    [ "$mode" = "images" ] || [ "$mode" = "all" ] && log_info "Images removed"
    log_info "Redeploy: $0 all"
}

# ========================================
# 查看日志
# ========================================
show_logs() {
    cd "$SCRIPT_DIR"
    if [ -n "${1:-}" ]; then
        compose logs -f "$1"
    else
        compose logs -f
    fi
}

# ========================================
# 查看状态
# ========================================
show_status() {
    cd "$SCRIPT_DIR"
    compose ps
}

# ========================================
# 日志聚合栈（VictoriaLogs + Vector + Grafana，可选组件，profiles: logging）
# 默认 infra/start 不会启动；通过 `logging` 子命令显式启停。
# ========================================
start_logging() {
    validate_logging_image_source
    require_strong_env_value GRAFANA_ADMIN_PASSWORD
    local max_disk_usage min_free_disk
    max_disk_usage=$(get_env_value VICTORIA_LOGS_MAX_DISK_USAGE_BYTES 10737418240)
    min_free_disk=$(get_env_value VICTORIA_LOGS_MIN_FREE_DISK_BYTES 2147483648)
    if ! [[ "$max_disk_usage" =~ ^[1-9][0-9]*$ ]]; then
        log_error "VICTORIA_LOGS_MAX_DISK_USAGE_BYTES 必须是大于 0 的字节数，禁止无限制写盘"
        exit 1
    fi
    if ! [[ "$min_free_disk" =~ ^[1-9][0-9]*$ ]]; then
        log_error "VICTORIA_LOGS_MIN_FREE_DISK_BYTES 必须是大于 0 的字节数"
        exit 1
    fi
    log_info "Starting logging stack (victoria-logs / vector / grafana)..."
    cd "$SCRIPT_DIR"
    compose --profile logging up -d victoria-logs vector grafana
    wait_for_services victoria-logs vector grafana

    local host_ip grafana_port grafana_user
    host_ip=$(hostname -I 2>/dev/null | awk '{print $1}' || echo "127.0.0.1")
    grafana_port=$(get_env_value GRAFANA_PORT 3000)
    grafana_user=$(get_env_value GRAFANA_ADMIN_USER admin)
    log_info "============================================"
    log_info " Logging stack started!"
    log_info "============================================"
    log_info ""
    log_info "  Grafana : http://${host_ip}:${grafana_port}/"
    log_info "            (login: ${grafana_user}; a new grafana_data volume takes its password from $ENV_FILE as GRAFANA_ADMIN_PASSWORD)"
    log_info "            an existing grafana_data volume keeps its previous admin password; after upgrading or rotating it, reset once:"
    log_info "            bash $0 compose --profile logging exec grafana grafana cli admin reset-admin-password"
    log_info "            (omit the password argument; enter it at the prompt so it stays out of shell history and host argv)"
    log_info ""
    log_info "  Stop    : $0 logging stop"
    log_info "  Status  : $0 logging status"
    log_info "============================================"
}

stop_logging() {
    log_info "Stopping logging stack (victoria-logs / vector / grafana)..."
    cd "$SCRIPT_DIR"
    compose --profile logging stop victoria-logs vector grafana
    log_info "Logging stack stopped"
}

status_logging() {
    cd "$SCRIPT_DIR"
    compose --profile logging ps victoria-logs vector grafana
}

# ========================================
# 使用说明
# ========================================
print_usage() {
    echo "Usage: $0 {infra|init-db|start|stop|stop-infra|stop-all|restart|update|recreate [service...]|local [service...]|clean [data|images|all]|logs [service]|status|verify|all|compose [--] <docker compose args>}"
    echo ""
    echo "  infra     - Start MySQL/Redis/MinIO and initialize database + MinIO bucket"
    echo "  init-db   - Initialize database and MinIO bucket (infra must be running)"
    echo "  start     - Start all services (infra + app) and verify"
    echo "  stop      - Stop all services (preserves data)"
    echo "  stop-infra- Stop infrastructure services only"
    echo "  stop-all  - Stop all services (same as stop)"
    echo "  restart   - Restart application services"
    echo "  update    - Pull/load images and recreate services"
    echo "  recreate  - Recreate services from LOCAL images (no pull)."
    echo "              Use after docker build + retag. Optional: recreate studio-manager studio-runtime studio-builder"
    echo "  local     - Deploy images from the latest docker/build.sh run (no retag or .env edits)."
    echo "  clean     - Remove containers, networks and VOLUMES (data lost). Optional: clean images|all"
    echo "  logs      - Tail service logs (optional: service name)"
    echo "  status    - Show service status"
    echo "  logging   - Manage optional logging stack (VictoriaLogs + Vector + Grafana)."
    echo "              Subcommands: logging start | stop | status  (default: start)"
    echo "  logging-remote - Manage L2 remote Vector on this app node (push to monitor node)."
    echo "              Subcommands: logging-remote start | stop | status  (default: start)"
    echo "  monitor   - Deploy L2 logging stack on this MONITOR node (VictoriaLogs+Grafana+gateway)."
    echo "              Subcommands: monitor start | stop | status  [--local-storage]  (default: start)"
    echo "  verify    - Verify HTTP health endpoints"
    echo "  all       - Pull/load images, start all services, and verify (first-time deploy)"
    echo "  compose   - Run a docker compose command with the image variables from .env exported"
    echo "              (e.g. compose -- exec mysql ..., compose --profile logging exec grafana ...)"
    echo "              (-- is optional only immediately after compose; pass compose options directly)"
    echo ""
    echo "  IMAGE_SOURCE in .env controls image acquisition:"
    echo "    ghcr      - Pull from GHCR (online)"
    echo "    dockerhub - Pull from Docker Hub (online)"
    echo "    offline   - Load from local images/*.tar (offline)"
    echo "    custom    - Use explicit STUDIO_*_IMAGE values"
}

# ========================================
# 主入口
# ========================================
detect_compose_cmd

case "${1:-}" in
    compose)
        # 维护命令透传：在线模式的 STUDIO_*_IMAGE 由 prepare_compose_env 导出，直接 docker compose
        # 会报 neither an image nor a build context；这里复用同一套解析且不做启动口令校验
        shift
        if [ "${1:-}" = "--" ]; then
            shift
        fi
        compose "$@"
        ;;
    infra)
        check_runtime_prerequisites
        check_image_prerequisites
        start_infra
        ;;
    init-db)
        check_runtime_prerequisites
        init_database
        ;;
    start)
        check_runtime_prerequisites
        check_image_prerequisites
        start_services
        ;;
    stop)
        check_docker_prerequisites
        stop_services
        ;;
    stop-infra)
        check_docker_prerequisites
        stop_infra
        ;;
    stop-all)
        check_docker_prerequisites
        stop_all
        ;;
    clean)
        check_docker_prerequisites
        clean_all "${2:-}"
        ;;
    restart)
        check_runtime_prerequisites
        check_image_prerequisites
        restart_services
        ;;
    update)
        check_runtime_prerequisites
        check_image_prerequisites
        update_services
        ;;
    recreate)
        # 用本地镜像重建容器（不 pull）。docker build + docker tag 后用此切换新镜像。
        # 可带参数指定服务：recreate studio-manager studio-runtime studio-builder
        check_runtime_prerequisites
        recreate_services "${@:2}"
        ;;
    local)
        check_runtime_prerequisites
        deploy_local_build "${@:2}"
        ;;
    logs)
        check_docker_prerequisites
        show_logs "${2:-}"
        ;;
    status)
        check_docker_prerequisites
        show_status
        ;;
    logging)
        check_docker_prerequisites
        case "${2:-start}" in
            start)      start_logging ;;
            stop)       stop_logging ;;
            status|ps)  status_logging ;;
            *) log_error "Usage: $0 logging [start|stop|status]"; exit 1 ;;
        esac
        ;;
    logging-remote)
        # L2：在 app 节点启动/停止远程 Vector（push 到监控节点）。
        check_docker_prerequisites
        VECTOR_SCRIPT="$SCRIPT_DIR/observability/scripts/deploy-vector.sh"
        if [ ! -f "$VECTOR_SCRIPT" ]; then
            log_error "L2 Vector 脚本不存在: $VECTOR_SCRIPT"
            exit 1
        fi
        bash "$VECTOR_SCRIPT" "${2:-start}"
        ;;
    monitor)
        # L2：在【监控节点】部署日志聚合栈（VictoriaLogs/Grafana/gateway）。转发到 observability 脚本。
        # 注意：不调 check_docker_prerequisites —— 那会创建 deploy/.env（app 节点用），监控节点不需要。
        # docker compose 检测由 deploy-monitor.sh 自身完成。监控节点只需此子命令。
        MONITOR_SCRIPT="$SCRIPT_DIR/observability/scripts/deploy-monitor.sh"
        if [ ! -f "$MONITOR_SCRIPT" ]; then
            log_error "L2 monitor 脚本不存在: $MONITOR_SCRIPT"
            exit 1
        fi
        bash "$MONITOR_SCRIPT" "${@:2}"
        ;;
    verify)
        check_docker_prerequisites
        verify_deployment
        ;;
    all)
        check_runtime_prerequisites
        check_image_prerequisites
        prepare_images
        start_services
        ;;
    *)
        print_usage
        exit 1
        ;;
esac
