#!/bin/bash

# 变量
APP_PATH=${APP_PATH:-/opt/cloud/studio-manager}
MICROSERVICE_NAME="studio-manager"
ACTIVE_PROFILES='manager'
if [[ "${spring_datasource_driver_class_name}" == org.postgresql.Driver ]]; then
    ACTIVE_PROFILES="${ACTIVE_PROFILES},postgres"
fi
PERCENT_AGE=${jvm_xmx_percent:-0.6}
DIRECT_RATIO=${jvm_direct_memory_ratio:-0.2}
DIRECT_CAP_MB=${jvm_direct_memory_cap_mb:-1024}
# https证书
if [ -z "$CB_CF_SERVER_KEYSTORE" ] || [ -z "$CB_CF_TRUST_KEYSTORE" ]; then
    echo "WARNING: SSL certificate env vars not set"
else
    mkdir -p ${APP_PATH}/ssl
    echo ${CB_CF_SERVER_KEYSTORE} | base64 --decode > ${APP_PATH}/ssl/server.keystore
    echo ${CB_CF_TRUST_KEYSTORE} | base64 --decode > ${APP_PATH}/ssl/trust.keystore
    chmod 700 ${APP_PATH}/ssl
    chmod 600 ${APP_PATH}/ssl/*.keystore
    echo "INFO: SSL certificate env vars set success"
fi
# 读取容器内存上限:cgroup v2 优先,其次 cgroup v1,均无有效值则回退宿主内存。
# 堆大小交给 JVM 容器感知(见下方 RAMPercentage),此 limit 仅用于计算堆外 direct 内存上限
limit_in_bytes=""
# cgroup v2:容器自身 cgroup 路径取自 /proc/self/cgroup 的 0:: 行(private cgroup
# namespace 下为根,--cgroupns=host 等场景为子路径),与 JVM 容器感知同口径;
# memory.max 值为 "max" 表示无限制
v2_path=$(awk -F: '/^0::/{print $3; exit}' /proc/self/cgroup 2>/dev/null)
if [ -f "/sys/fs/cgroup/${v2_path#/}/memory.max" ]; then
  v=$(cat "/sys/fs/cgroup/${v2_path#/}/memory.max" 2>/dev/null)
  if [ -n "$v" ] && [ "$v" != "max" ]; then limit_in_bytes=$v; fi
elif [ -f /sys/fs/cgroup/memory/memory.limit_in_bytes ]; then
  v=$(cat /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null)
  if [ -n "$v" ] && [ "$v" != "9223372036854771712" ]; then limit_in_bytes=$v; fi
fi
if [ -n "$limit_in_bytes" ]; then
  limit_in_mb=$((${limit_in_bytes} / 1048576))
else
  limit_in_mb=$(free -m | awk '/^Mem:/{print $2}')
fi

# 堆:不再手算 -Xms/-Xmx(旧逻辑在 cgroup v2 宿主上读不到 v1 文件,回退按宿主内存计算,
# 堆超过容器 hard limit 被 OOM kill)。改用 RAMPercentage,由 JVM 自身感知容器实际内存
# (JDK 15+ 原生支持 cgroup v1/v2/k8s 限额),语义等价 limit×jvm_xmx_percent
RAM_PERCENTAGE=$(awk "BEGIN {printf \"%.0f\", $PERCENT_AGE * 100}")

direct_size=$(awk "BEGIN {printf \"%.0f\", $limit_in_mb * $DIRECT_RATIO}")
if [ "$direct_size" -gt "$DIRECT_CAP_MB" ]; then
  direct_size=$DIRECT_CAP_MB
fi
MAX_DIRECT_MEMORY_SIZE=${direct_size}m

# 启动服务
exec java -XX:InitialRAMPercentage=${RAM_PERCENTAGE} -XX:MaxRAMPercentage=${RAM_PERCENTAGE} \
  -XX:MaxDirectMemorySize=${MAX_DIRECT_MEMORY_SIZE} \
  -Dfile.encoding=UTF-8 \
  -jar ${APP_PATH}/app/${MICROSERVICE_NAME}.jar \
  --spring.config.additional-location=${APP_PATH}/config/ \
  --spring.profiles.active=${ACTIVE_PROFILES} \
  --logging.config=${APP_PATH}/config/log4j2.xml
