#!/usr/bin/env bash
# VideoClaw 埋点数据查询脚本（纯 Shell + curl）
#
# 用法：
#   ./scripts/analytics.sh usage                        # 1. 今日生成量
#   ./scripts/analytics.sh usage 2026-12-06             # 1. 指定单日生成量
#   ./scripts/analytics.sh usage 2026-12-01 2026-12-06  # 1. 指定日期区间生成量
#   ./scripts/analytics.sh running                      # 2. 当前运行状态
#   ./scripts/analytics.sh queue                        # 3. 当前排队数
#   ./scripts/analytics.sh resources                    # 4. 当前资源池运行情况
#   ./scripts/analytics.sh all [日期 | 起始日期 结束日期]  # 一次性查询全部 4 项
#
# 可选配置（环境变量或全局参数）：
#   VC_ANALYTICS_BASE_URL="http://127.0.0.1:8500"
#   VC_ANALYTICS_ADMIN="admin"
#   ./scripts/analytics.sh -u http://127.0.0.1:8500 -a admin all

set -euo pipefail

BASE_URL="${VC_ANALYTICS_BASE_URL:-http://127.0.0.1:8500}"
ADMIN="${VC_ANALYTICS_ADMIN:-admin}"

usage_help() {
  cat <<'EOF'
VideoClaw 埋点数据查询脚本（Shell + curl）

用法:
  ./scripts/analytics.sh [-u BASE_URL] [-a ADMIN] <模块> [参数...]

模块:
  usage [YYYY-MM-DD | START_DATE END_DATE]   1. 按日期获取生成量（不传默认今天）
  running                                     2. 当前运行状态
  queue                                       3. 当前排队数
  resources                                   4. 当前资源池运行情况
  all [YYYY-MM-DD | START_DATE END_DATE]      一次性查询全部 4 项

选项:
  -u, --base-url URL   后端地址（默认 http://127.0.0.1:8500，可用 VC_ANALYTICS_BASE_URL 覆盖）
  -a, --admin LOGIN    管理员登录名（默认 admin，可用 VC_ANALYTICS_ADMIN 覆盖）
  -h, --help           显示帮助
EOF
}

format_json() {
  if command -v jq >/dev/null 2>&1; then
    jq .
  else
    cat
    printf '\n'
  fi
}

call_api() {
  local path="$1"
  local url="${BASE_URL%/}${path}"
  local tmp
  tmp="$(mktemp)"
  local http_code
  http_code="$(curl -sS -o "$tmp" -w "%{http_code}" -H "X-User-Login-Name: ${ADMIN}" "$url")" || {
    rm -f "$tmp"
    echo "错误: 无法连接 ${url}" >&2
    return 1
  }
  if [[ "$http_code" -lt 200 || "$http_code" -ge 300 ]]; then
    echo "错误: HTTP ${http_code} (${url})" >&2
    cat "$tmp" >&2
    printf '\n' >&2
    rm -f "$tmp"
    return 1
  fi
  format_json < "$tmp"
  rm -f "$tmp"
}

cmd_usage() {
  local path="/api/analytics/usage"
  if [[ $# -eq 1 ]]; then
    path="${path}?date=$1"
  elif [[ $# -ge 2 ]]; then
    path="${path}?start_date=$1&end_date=$2"
  fi
  call_api "$path"
}

cmd_running() {
  call_api "/api/analytics/running"
}

cmd_queue() {
  call_api "/api/analytics/queue"
}

cmd_resources() {
  call_api "/api/analytics/resources"
}

cmd_all() {
  echo "=== 1. 生成量统计 (usage) ==="
  cmd_usage "$@"
  echo ""
  echo "=== 2. 当前运行状态 (running) ==="
  cmd_running
  echo ""
  echo "=== 3. 当前排队数 (queue) ==="
  cmd_queue
  echo ""
  echo "=== 4. 当前资源池运行情况 (resources) ==="
  cmd_resources
}

# 解析全局选项
while [[ $# -gt 0 ]]; do
  case "$1" in
    -u|--base-url)
      BASE_URL="${2:?缺少 --base-url 参数}"
      shift 2
      ;;
    -a|--admin)
      ADMIN="${2:?缺少 --admin 参数}"
      shift 2
      ;;
    -h|--help)
      usage_help
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

if [[ $# -lt 1 ]]; then
  usage_help
  exit 1
fi

MODULE="$1"
shift

case "$MODULE" in
  usage)     cmd_usage "$@" ;;
  running)   cmd_running ;;
  queue)     cmd_queue ;;
  resources) cmd_resources ;;
  all)       cmd_all "$@" ;;
  *)
    echo "未知模块: ${MODULE}" >&2
    usage_help >&2
    exit 1
    ;;
esac
