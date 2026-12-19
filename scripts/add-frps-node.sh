#!/usr/bin/env bash
set -Eeuo pipefail

# frp-manager-lite 一键添加 frps 节点（小白友好版）
# 在新的 VPS 上运行，全中文交互，零脑力。
#
# 在新节点机器上通过已部署的面板获取并运行：
#   bash <(curl -fsSL https://你的面板地址/add-frps-node.sh)
#
# 高级用户也可用环境变量跳过交互：
#   PANEL_URL=... SETUP_KEY=... NODE_NAME=hk-01 bash add-frps-node.sh

FRP_STABLE_VERSION="${FRP_STABLE_VERSION:-0.66.0}"
FRP_VERSION="${FRP_VERSION:-}"
FRP_CHANNEL="${FRP_CHANNEL:-}"
NODE_NAME="${NODE_NAME:-}"
REGION="${REGION:-}"
FRPS_BIND_PORT="${FRPS_BIND_PORT:-7000}"
FRPS_TOKEN="${FRPS_TOKEN:-}"
PORT_START="${PORT_START:-}"
PORT_END="${PORT_END:-}"
VHOST_HTTP_PORT="${VHOST_HTTP_PORT:-}"
VHOST_HTTPS_PORT="${VHOST_HTTPS_PORT:-}"
FRPS_DASHBOARD_PORT="${FRPS_DASHBOARD_PORT:-7500}"
FRPS_DASHBOARD_USER="${FRPS_DASHBOARD_USER:-admin}"
FRPS_DASHBOARD_PWD="${FRPS_DASHBOARD_PWD:-}"
BANDWIDTH_MBPS="${BANDWIDTH_MBPS:-0}"
NOTE="${NOTE:-}"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
log()  { echo -e "${GREEN}✅${NC} $*"; }
warn() { echo -e "${YELLOW}⚠️${NC}  $*"; }
err()  { echo -e "${RED}❌${NC} $*"; exit 1; }

# `curl ... | sudo bash` 会把 stdin 用作脚本内容；交互输入必须从控制终端读取，
# 否则 read 会把后续脚本源码当成用户输入。
# 若没有控制终端（例如面板生成的一键命令已把参数全部通过环境变量传入、非交互执行），
# 则回退到 stdin，且不会因为打开 /dev/tty 失败而被 `set -e` 直接终止。
if ! { exec 3</dev/tty; } 2>/dev/null; then
  exec 3<&0
fi

ask() {
  local __var="$1"
  local __prompt="$2"
  local __value=""
  if [[ ! -t 3 ]]; then
    err "当前没有可交互终端，请改用环境变量传参或在终端中运行脚本"
  fi
  read -r -p "$__prompt" __value <&3
  printf -v "$__var" '%s' "$__value"
}

ask_secret() {
  local __var="$1"
  local __prompt="$2"
  local __value=""
  if [[ ! -t 3 ]]; then
    err "当前没有可交互终端，请改用环境变量传参或在终端中运行脚本"
  fi
  read -r -s -p "$__prompt" __value <&3
  echo
  printf -v "$__var" '%s' "$__value"
}

url_encode() {
  python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1"
}

resolve_latest_frp_version() {
  local latest
  latest="$(curl -fsSL --connect-timeout 10 https://api.github.com/repos/fatedier/frp/releases/latest | python3 -c '
import json, sys
try:
    tag = json.load(sys.stdin).get("tag_name", "")
    print(tag[1:] if tag.startswith("v") else tag)
except Exception:
    sys.exit(1)
')" || err "获取 frp 最新版失败，请检查网络或直接设置 FRP_VERSION"
  [[ -n "$latest" ]] || err "获取 frp 最新版失败：GitHub 返回为空"
  printf '%s\n' "$latest"
}

select_frp_version() {
  if [[ -n "$FRP_VERSION" ]]; then
    log "使用指定 frp 版本：${FRP_VERSION}"
    return 0
  fi

  local choice="${FRP_CHANNEL}"
  if [[ -z "$choice" ]]; then
    if [[ -t 3 ]]; then
      echo ''
      echo -e "${CYAN}━━━ 第 0 步：选择 frp 版本 ━━━${NC}"
      echo "  1) 稳定版 v${FRP_STABLE_VERSION}（推荐）"
      echo "  2) 最新版（自动读取 GitHub Releases）"
      ask choice "  请选择 [1/2，默认 1]："
      choice="${choice:-1}"
    else
      choice="stable"
    fi
  fi

  case "${choice,,}" in
    1|stable|stable版|稳定|稳定版)
      FRP_VERSION="$FRP_STABLE_VERSION"
      FRP_CHANNEL="stable"
      ;;
    2|latest|latest版|最新|最新版)
      FRP_VERSION="$(resolve_latest_frp_version)"
      FRP_CHANNEL="latest"
      ;;
    *)
      err "未知 frp 版本选项：${choice}（请输入 1/2、stable/latest，或直接设置 FRP_VERSION）"
      ;;
  esac
  log "frp 安装版本：${FRP_CHANNEL} → v${FRP_VERSION}"
}


detect_system_arch() {
  SYSTEM_ARCH="$(uname -m)"
  case "$SYSTEM_ARCH" in
    x86_64|amd64) FRP_ARCH="amd64" ;;
    aarch64|arm64) FRP_ARCH="arm64" ;;
    armv7l|armv7*) FRP_ARCH="arm" ;;
    armv6l|armv6*) FRP_ARCH="arm" ;;
    i386|i686) FRP_ARCH="386" ;;
    *) err "不支持的 CPU 架构：${SYSTEM_ARCH}（支持 x86_64/amd64、arm64/aarch64、armv6/armv7、i386/i686）" ;;
  esac
  log "系统架构检测通过：${SYSTEM_ARCH} → frp linux_${FRP_ARCH}"
}

# ── 交互式引导 ──────────────────────────────────────────────

detect_system_arch
select_frp_version

echo ''
echo -e "${CYAN}  ╔══════════════════════════════════════╗${NC}"
echo -e "${CYAN}  ║   frp-manager-lite · 添加 frps 节点  ║${NC}"
echo -e "${CYAN}  ╚══════════════════════════════════════╝${NC}"
echo ''
echo '  本脚本会：'
echo '    ① 向你的面板注册新节点'
echo '    ② 安装并启动 frps'
echo '    ③ 配置 systemd 开机自启'
echo '    ④ 接入面板监控并安装端口限速同步'
echo ''
echo '  需要提前准备：'
echo '    · 面板地址（如 https://panel.example.com）'
echo '    · 面板后台 → 仪表盘 → 运维入口 → FML_SETUP_KEY'
echo '    · 本机公网 IP 已开放对应端口（防火墙 / 安全组）'
echo ''

# ── 第 1 步：面板连接信息 ──────────────────────────────────

PANEL_URL="${PANEL_URL:-}"
SETUP_KEY="${SETUP_KEY:-}"

echo -e "${CYAN}━━━ 第 1 步：连接你的面板 ━━━${NC}"
echo ''

while [[ -z "$PANEL_URL" ]]; do
  ask PANEL_URL "  面板地址（例如 https://panel.example.com）："
done
if [[ "$PANEL_URL" =~ /$ ]]; then PANEL_URL="${PANEL_URL%/}"; fi

while [[ -z "$SETUP_KEY" ]]; do
  ask_secret SETUP_KEY "  FML_SETUP_KEY（在面板后台 → 仪表盘 → 运维入口查看，不回显）："
  SETUP_KEY="$(echo "$SETUP_KEY" | tr -d '[:space:]')"
  if [[ ${#SETUP_KEY} -lt 8 ]]; then
    echo '  ❌ 密钥太短，至少 8 位'
    SETUP_KEY=""
  fi
done

# 检查面板连通性
echo ''
log "正在连接面板 ${PANEL_URL} …"
if ! curl -fsS --connect-timeout 5 "${PANEL_URL}/api/csrf" >/dev/null 2>&1; then
  warn "面板连接失败，但继续执行（可能是 HTTPS / 网络问题）"
fi

# ── 第 2 步：节点信息 ──────────────────────────────────────

echo ''
echo -e "${CYAN}━━━ 第 2 步：节点信息 ━━━${NC}"
echo ''

# 自动检测公网 IP
SERVER_IP="${SERVER_IP:-}"
if [[ -z "$SERVER_IP" ]]; then
  SERVER_IP="$(curl -fsS --connect-timeout 5 ifconfig.me 2>/dev/null || \
                curl -fsS --connect-timeout 5 ipinfo.io/ip 2>/dev/null || \
                hostname -I 2>/dev/null | awk '{print $1}' || echo "")"
fi

while [[ -z "$NODE_NAME" ]]; do
  ask NODE_NAME "  节点名称（面板显示名，支持中文；仅用于展示）："
done

# 目录与 systemd 单元名必须是 ASCII：中文节点名生成安全 slug（小写字母数字短横线，不能则用 node-<hash>）
NODE_SLUG="$(python3 - "$NODE_NAME" <<'NODESLUG'
import hashlib, re, sys
name = sys.argv[1].strip()
slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
# 若中文名只剩数字/单一短串，或与中文混合丢失语义，一律用 node-<hash> 保证唯一且可读
has_non_ascii = any(ord(c) > 127 for c in name)
if slug and not has_non_ascii and re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
    print(slug[:48])
else:
    print("node-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8])
NODESLUG
)"
if [[ -z "$NODE_SLUG" ]]; then NODE_SLUG="frps-node"; fi

while [[ -z "$REGION" ]]; do
  ask REGION "  地区名称（如 香港、东京、洛杉矶）："
done

while [[ -z "$SERVER_IP" ]]; do
  ask SERVER_IP "  本机公网 IP："
done
echo -e "  → 公网 IP：${GREEN}${SERVER_IP}${NC}"

# ── 第 3 步：端口配置 ──────────────────────────────────────

echo ''
echo -e "${CYAN}━━━ 第 3 步：端口配置 ━━━${NC}"
echo ''

while [[ -z "$FRPS_BIND_PORT" ]] || ! [[ "$FRPS_BIND_PORT" =~ ^[0-9]+$ ]]; do
  ask FRPS_BIND_PORT "  frps 通信端口 [7000]："
  FRPS_BIND_PORT="${FRPS_BIND_PORT:-7000}"
done

while [[ -z "$FRPS_TOKEN" ]]; do
  ask_secret FRPS_TOKEN "  frps 鉴权 token（至少 6 位，不回显）："
  if [[ ${#FRPS_TOKEN} -lt 6 ]]; then
    echo '  ❌ token 至少 6 位'
    FRPS_TOKEN=""
  fi
done

while [[ -z "$PORT_START" ]] || ! [[ "$PORT_START" =~ ^[0-9]+$ ]]; do
  ask PORT_START "  用户端口池起始（例如 30000）："
done

while [[ -z "$PORT_END" ]] || ! [[ "$PORT_END" =~ ^[0-9]+$ ]]; do
  ask PORT_END "  用户端口池结束（例如 30199）："
done

if [[ $PORT_END -le $PORT_START ]]; then
  err "端口池范围不合法：${PORT_START}-${PORT_END}，结束必须大于起始"
fi

PORT_COUNT=$((PORT_END - PORT_START + 1))
if [[ $PORT_COUNT -gt 20000 ]]; then
  err "端口池太大（${PORT_COUNT} 个），单节点最多 20000 个端口"
fi
echo -e "  → 端口池：${PORT_START}-${PORT_END}（共 ${PORT_COUNT} 个）"

# ── vhost 端口（http/tcpmux/https 协议用，可跳过） ──────────

for spec in "VHOST_HTTP_PORT:HTTP" "VHOST_HTTPS_PORT:HTTPS"; do
  var="${spec%%:*}"; label="${spec##*:}"
  if [[ -n "${!var}" ]]; then
    [[ "${!var}" =~ ^[0-9]+$ ]] || err "vhost ${label} 端口必须是数字：${!var}"
  elif [[ -t 3 ]]; then
    while true; do
      ask "$var" "  vhost ${label} 端口（http/https 协议用，回车跳过）："
      [[ -z "${!var}" ]] && break
      [[ "${!var}" =~ ^[0-9]+$ ]] && break
      echo '  ❌ 端口必须是数字'
    done
  fi
done

if [[ -n "$VHOST_HTTP_PORT" && "$VHOST_HTTP_PORT" -eq "$FRPS_BIND_PORT" ]]; then
  err "vhost HTTP 端口不能与 frps 通信端口 ${FRPS_BIND_PORT} 相同"
fi
if [[ -n "$VHOST_HTTPS_PORT" && "$VHOST_HTTPS_PORT" -eq "$FRPS_BIND_PORT" ]]; then
  err "vhost HTTPS 端口不能与 frps 通信端口 ${FRPS_BIND_PORT} 相同"
fi
if [[ -n "$VHOST_HTTP_PORT" && -n "$VHOST_HTTPS_PORT" && "$VHOST_HTTP_PORT" == "$VHOST_HTTPS_PORT" ]]; then
  err "vhost HTTP 与 HTTPS 端口不能相同"
fi
if [[ -n "$VHOST_HTTP_PORT" && "$PORT_START" -le "$VHOST_HTTP_PORT" && "$VHOST_HTTP_PORT" -le "$PORT_END" ]]; then
  err "vhost HTTP 端口落在用户端口池 ${PORT_START}-${PORT_END} 内，会被分配给用户"
fi
if [[ -n "$VHOST_HTTPS_PORT" && "$PORT_START" -le "$VHOST_HTTPS_PORT" && "$VHOST_HTTPS_PORT" -le "$PORT_END" ]]; then
  err "vhost HTTPS 端口落在用户端口池 ${PORT_START}-${PORT_END} 内，会被分配给用户"
fi

if [[ -n "${PROTOCOLS:-}" ]]; then
  : # 面板新增节点表单已勾选协议，直接沿用
else
  PROTOCOLS='["tcp","udp"'
  if [[ -n "$VHOST_HTTP_PORT" ]]; then PROTOCOLS="$PROTOCOLS,\"http\",\"tcpmux\""; fi
  if [[ -n "$VHOST_HTTPS_PORT" ]]; then PROTOCOLS="$PROTOCOLS,\"https\""; fi
  PROTOCOLS="$PROTOCOLS]"
fi
echo -e "  → 开放协议：${PROTOCOLS}"

# ── dashboard 凭据 ───────────────────────────────────────────

if [[ -z "$FRPS_DASHBOARD_PWD" ]]; then
  FRPS_DASHBOARD_PWD="$(openssl rand -base64 12 2>/dev/null || python3 -c "import secrets; print(secrets.token_urlsafe(12))")"
fi
DASHBOARD_URL="${DASHBOARD_URL:-http://${SERVER_IP}:${FRPS_DASHBOARD_PORT}}"

# ── 第 4 步：注册到面板 ────────────────────────────────────

echo ''
echo -e "${CYAN}━━━ 第 4 步：注册到面板 ━━━${NC}"
log "正在注册节点 ${NODE_NAME}（${REGION}）…"

PAYLOAD="$(python3 -c "
import json, sys
print(json.dumps({
    'setup_key': sys.argv[1],
    'name': sys.argv[2],
    'region': sys.argv[3],
    'server_addr': sys.argv[4],
    'server_port': int(sys.argv[5]),
    'auth_token': sys.argv[6],
    'port_start': int(sys.argv[7]),
    'port_end': int(sys.argv[8]),
    'web_port': int(sys.argv[9]),
    'dashboard_url': sys.argv[10],
    'dashboard_user': sys.argv[11],
    'dashboard_password': sys.argv[12],
    'bandwidth_mbps': int(sys.argv[13] or 0),
    'note': sys.argv[14],
    'protocols': json.loads(sys.argv[15]),
    'vhost_http_port': int(sys.argv[16] or 0),
    'vhost_https_port': int(sys.argv[17] or 0)
}, ensure_ascii=False))
" "$SETUP_KEY" "$NODE_NAME" "$REGION" "$SERVER_IP" "$FRPS_BIND_PORT" "$FRPS_TOKEN" "$PORT_START" "$PORT_END" "$FRPS_DASHBOARD_PORT" "$DASHBOARD_URL" "$FRPS_DASHBOARD_USER" "$FRPS_DASHBOARD_PWD" "${BANDWIDTH_MBPS:-0}" "$NOTE" "$PROTOCOLS" "${VHOST_HTTP_PORT:-0}" "${VHOST_HTTPS_PORT:-0}")"

API_RESP="$(set +e; curl -sS --connect-timeout 10 -X POST "${PANEL_URL}/api/setup/register-node" \
  -H "Content-Type: application/json" \
  -d "${PAYLOAD}")"

if echo "$API_RESP" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get('ok') else 1)" 2>/dev/null; then
  NODE_ID="$(echo "$API_RESP" | python3 -c "import json,sys; print(json.load(sys.stdin).get('node_id',''))")"
  log "面板注册成功！节点 ID：${NODE_ID}"
else
  echo ''
  err "面板返回：${API_RESP}"
fi

# 安装前先卸载旧安装：停用旧 frps / fml-agent / 端口限速同步的 systemd 单元并移除 unit 文件；
# 不删除数据目录与旧 frps 配置（frps 仍会按后面逻辑复用或重装）。
uninstall_old_install() {
  if ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  local found=0 unit svc pid cg
  local old_units=()

  # 1) 正在运行的 frps 进程所属的 systemd 单元
  if command -v pgrep >/dev/null 2>&1; then
    for pid in $(pgrep -x frps 2>/dev/null || true); do
      cg="$(cat "/proc/${pid}/cgroup" 2>/dev/null || true)"
      for part in $(echo "$cg" | tr '/' '\n'); do
        case "$part" in
          *.service) old_units+=("$part") ;;
        esac
      done
    done
  fi

  # 2) /etc/systemd/system 下旧的 frps / fml-agent / fml-port-rate-limit 单元
  local f base
  for f in /etc/systemd/system/frps.service /etc/systemd/system/frps-*.service \
           /etc/systemd/system/fml-agent-*.service \
           /etc/systemd/system/fml-port-rate-limit-*.service \
           /etc/systemd/system/fml-port-rate-limit-*.timer; do
    [[ -f "$f" ]] || continue
    base="$(basename "$f")"
    old_units+=("$base")
  done

  # 去重
  local dedup=() seen
  for unit in "${old_units[@]}"; do
    seen=0
    for svc in "${dedup[@]}"; do
      [[ "$svc" == "$unit" ]] && { seen=1; break; }
    done
    [[ "$seen" == "0" ]] && dedup+=("$unit")
  done
  old_units=("${dedup[@]}")

  for unit in "${old_units[@]}"; do
    found=1
    svc="${unit%.service}"
    log "发现旧安装：${unit}，先停用并移除"
    systemctl stop "${unit}" >/dev/null 2>&1 || true
    systemctl disable "${unit}" >/dev/null 2>&1 || true
    if [[ -f "/etc/systemd/system/${unit}" ]]; then
      rm -f "/etc/systemd/system/${unit}"
    fi
    # 单元可能通过 enable 建立了软链，一并清理
    rm -f "/etc/systemd/system/multi-user.target.wants/${unit}" 2>/dev/null || true
    rm -f "/etc/systemd/system/timers.target.wants/${unit}" 2>/dev/null || true
  done

  # 3) 按名字（无 .service 后缀）调用 systemctl 时的遗漏
  for svc in frps frps.service; do
    if systemctl is-active --quiet "$svc" 2>/dev/null || systemctl is-enabled --quiet "$svc" 2>/dev/null; then
      systemctl stop "$svc" >/dev/null 2>&1 || true
      systemctl disable "$svc" >/dev/null 2>&1 || true
      found=1
    fi
  done

  # 4) 旧 agent 配置与状态：卸载时一并清掉，避免残留旧 service 名
  if [[ -f /etc/fml-agent.json ]]; then
    rm -f /etc/fml-agent.json
    found=1
    log "已清理旧 /etc/fml-agent.json"
  fi
  rm -rf /var/lib/fml-agent 2>/dev/null || true

  # 5) 旧限速同步的 iptables 链与 qdisc（尽力而为）
  if command -v iptables >/dev/null 2>&1; then
    iptables -t mangle -D OUTPUT -j FML_RATE_LIMIT >/dev/null 2>&1 || true
    iptables -t mangle -F FML_RATE_LIMIT >/dev/null 2>&1 || true
    iptables -t mangle -X FML_RATE_LIMIT >/dev/null 2>&1 || true
  fi

  if [[ "$found" == "1" ]]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
    log "旧安装已卸载，开始安装新版本"
  else
    log "未发现旧安装，直接安装"
  fi
}

# ── 第 5 步：安装 frps ────────────────────────────────────

echo ''
echo -e "${CYAN}━━━ 第 5 步：安装 frps ━━━${NC}"

# 安装前先检查旧安装并卸载（停旧服务、移除旧 unit），再继续安装
uninstall_old_install

FRPS_DIR="/opt/frps-${NODE_SLUG}"
SERVICE_NAME="frps-${NODE_SLUG}"
CONFIG_PATH=""
MANAGED_BY_SYSTEMD=1

# 先看有没有正在运行的 frps 进程：有就沿用它的位置（二进制目录 / 配置 / systemd 服务）
EXISTING_FRPS_PID=""; EXISTING_FRPS_DIR=""; EXISTING_FRPS_CONF=""; EXISTING_FRPS_SERVICE=""
detect_running_frps() {
  command -v pgrep >/dev/null 2>&1 || return 0
  local pid exe conf svc
  for pid in $(pgrep -x frps 2>/dev/null || true); do
    exe="$(readlink -f "/proc/${pid}/exe" 2>/dev/null || true)"
    [[ -n "$exe" && -x "$exe" ]] || continue
    conf="$(tr '\0' '\n' < "/proc/${pid}/cmdline" 2>/dev/null | sed -n '/^-c$/{n;p;}' | head -1)"
    svc="$(sed -n 's#^.*/\([^/]*\.service\)$#\1#p' "/proc/${pid}/cgroup" 2>/dev/null | head -1)"
    EXISTING_FRPS_PID="$pid"
    EXISTING_FRPS_DIR="$(dirname "$exe")"
    EXISTING_FRPS_CONF="$conf"
    EXISTING_FRPS_SERVICE="$svc"
    return 0
  done
}
detect_running_frps

NEED_INSTALL_FRPS=1
if [[ -n "$EXISTING_FRPS_DIR" ]]; then
  FRPS_DIR="$EXISTING_FRPS_DIR"
  [[ -n "$EXISTING_FRPS_SERVICE" ]] && SERVICE_NAME="$EXISTING_FRPS_SERVICE"
  CONFIG_PATH="${EXISTING_FRPS_CONF:-${FRPS_DIR}/frps.toml}"
  NEED_INSTALL_FRPS=0
  if [[ -z "$EXISTING_FRPS_SERVICE" ]]; then MANAGED_BY_SYSTEMD=0; fi
  log "检测到正在运行的 frps（PID ${EXISTING_FRPS_PID}）：${FRPS_DIR}"
  log "将重写配置 ${CONFIG_PATH} 并重启服务 ${SERVICE_NAME}（不重新下载）"
elif [[ -x "${FRPS_DIR}/frps" ]]; then
  CONFIG_PATH="${FRPS_DIR}/frps.toml"
  CURRENT_FRPS_VERSION="$(${FRPS_DIR}/frps --version 2>/dev/null || true)"
  if [[ "$CURRENT_FRPS_VERSION" == "$FRP_VERSION" ]]; then
    NEED_INSTALL_FRPS=0
    log "检测到已安装 frps ${FRP_VERSION}（未运行），跳过下载"
  else
    warn "检测到已有 frps 版本 ${CURRENT_FRPS_VERSION:-未知}，将替换为 ${FRP_VERSION}"
  fi
else
  CONFIG_PATH="${FRPS_DIR}/frps.toml"
fi
mkdir -p "${FRPS_DIR}"
[[ -n "$CONFIG_PATH" ]] || CONFIG_PATH="${FRPS_DIR}/frps.toml"

if [[ "$NEED_INSTALL_FRPS" == "1" ]]; then
  log "下载 frps ${FRP_VERSION} (${FRP_ARCH}) …"
  TARBALL="frp_${FRP_VERSION}_linux_${FRP_ARCH}.tar.gz"
  URL="https://github.com/fatedier/frp/releases/download/v${FRP_VERSION}/${TARBALL}"
  TMPD="$(mktemp -d)"
  curl -fsSL -# "$URL" -o "${TMPD}/${TARBALL}"
  tar xzf "${TMPD}/${TARBALL}" -C "$TMPD"
  cp "${TMPD}/frp_${FRP_VERSION}_linux_${FRP_ARCH}/frps" "${FRPS_DIR}/frps"
  rm -rf "$TMPD"
  chmod +x "${FRPS_DIR}/frps"
  log "frps 安装完成：$(${FRPS_DIR}/frps --version 2>/dev/null | sed 's/^/frps /')"
fi

# ── 生成配置 ────────────────────────────────────────────────

# 从面板地址提取域名用于 httpPlugins
PANEL_HOST="${PANEL_URL#https://}"
PANEL_HOST="${PANEL_HOST#http://}"
NODE_TOKEN_QUERY="$(url_encode "${FRPS_TOKEN}")"

cat > "${CONFIG_PATH}" << EOF
# ───────────────────────────────────
# frp-manager-lite frps 节点：${NODE_NAME}
# 地区：${REGION}
# 生成时间：$(date '+%Y-%m-%d %H:%M:%S')
# frp ${FRP_VERSION}
# ───────────────────────────────────

bindAddr = "0.0.0.0"
bindPort = ${FRPS_BIND_PORT}
kcpBindPort = ${FRPS_BIND_PORT}

auth.method = "token"
auth.token = "${FRPS_TOKEN}"

# frp 0.66+ 传输层优化
transport.tcpMux = true
transport.maxPoolCount = 5

# 仪表盘（仅建议内网访问）
webServer.addr = "0.0.0.0"
webServer.port = ${FRPS_DASHBOARD_PORT}
webServer.user = "${FRPS_DASHBOARD_USER}"
webServer.password = "${FRPS_DASHBOARD_PWD}"

# 回调面板验权：带上节点身份，面板会校验账号、节点和端口归属。
[[httpPlugins]]
name = "frp-manager-lite-auth"
addr = "${PANEL_HOST}"
path = "/frp-plugin?node_id=${NODE_ID}&node_token=${NODE_TOKEN_QUERY}"
ops = ["Login", "NewProxy"]

# Prometheus 监控指标
EOF

log "配置文件已生成：${CONFIG_PATH}"

# vhost 监听端口：仅当配置了才写入（http/tcpmux/https 协议依赖）
if [[ -n "$VHOST_HTTP_PORT" ]]; then
  sed -i "/^kcpBindPort = /a vhostHTTPPort = ${VHOST_HTTP_PORT}" "${CONFIG_PATH}"
fi
if [[ -n "$VHOST_HTTPS_PORT" ]]; then
  sed -i "/^kcpBindPort = /a vhostHTTPSPort = ${VHOST_HTTPS_PORT}" "${CONFIG_PATH}"
fi
if [[ -n "$VHOST_HTTP_PORT" || -n "$VHOST_HTTPS_PORT" ]]; then
  log "vhost 监听：HTTP=${VHOST_HTTP_PORT:-未启用} HTTPS=${VHOST_HTTPS_PORT:-未启用}（记得在防火墙/安全组放行）"
fi

# ── systemd 服务 ────────────────────────────────────────────

if [[ "$MANAGED_BY_SYSTEMD" == "1" ]]; then
  if [[ ! -f "/etc/systemd/system/${SERVICE_NAME}.service" ]]; then
    cat > "/etc/systemd/system/${SERVICE_NAME}.service" << EOF
[Unit]
Description=frps node ${NODE_NAME} (${REGION}) for frp-manager-lite
After=network.target

[Service]
Type=simple
ExecStart=${FRPS_DIR}/frps -c ${CONFIG_PATH}
Restart=always
RestartSec=10
LimitNOFILE=1048576

[Install]
WantedBy=multi-user.target
EOF
  else
    log "复用已有 systemd 服务：${SERVICE_NAME}"
  fi
  systemctl daemon-reload
  systemctl enable "${SERVICE_NAME}" >/dev/null 2>&1 || true
  systemctl restart "${SERVICE_NAME}"
else
  warn "运行中的 frps 不由 systemd 管理；已重写配置 ${CONFIG_PATH}，请手动重启该 frps 进程使其生效"
fi

# ── 等待启动 ────────────────────────────────────────────────

echo ''
log "等待 frps 启动…"
sleep 2
for _ in $(seq 1 10); do
  if ss -tlnp 2>/dev/null | grep -q ":${FRPS_BIND_PORT}" || netstat -tlnp 2>/dev/null | grep -q ":${FRPS_BIND_PORT}"; then
    break
  fi
  sleep 1
done

if ss -tlnp 2>/dev/null | grep -q ":${FRPS_BIND_PORT}" || netstat -tlnp 2>/dev/null | grep -q ":${FRPS_BIND_PORT}"; then
  log "frps 已启动 ✅"
else
  warn "frps 可能未成功启动，检查日志：journalctl -u ${SERVICE_NAME} -n 30"
fi

# ── vhost 协议就绪回执 ────────────────────────────────
# 注册先于 frps 安装：http/tcpmux/https 需面板探测到 vhost 端口实际监听才开放。
# frps 起来后重发同一份注册（幂等），让面板完成就绪确认。
if [[ -n "${VHOST_HTTP_PORT}" || -n "${VHOST_HTTPS_PORT}" ]] && ss -tlnp 2>/dev/null | grep -q ":${FRPS_BIND_PORT}"; then
  log "回执面板确认 vhost 协议就绪…"
  RECONFIRM="$(set +e; curl -sS --connect-timeout 10 -X POST "${PANEL_URL}/api/setup/register-node" \
    -H "Content-Type: application/json" \
    -d "${PAYLOAD}")"
  if echo "${RECONFIRM}" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get('ok') else 1)" 2>/dev/null; then
    log "vhost 协议就绪已确认"
  else
    warn "vhost 协议就绪确认未成功（不影响 frps 运行），面板稍后会自动重试确认"
  fi
fi

# ── 端口限速同步 ────────────────────────────────────────────

install_rate_limit_sync() {
  if [[ "${ENABLE_PORT_RATE_LIMIT:-1}" != "1" ]]; then
    warn "已跳过端口限速同步安装（ENABLE_PORT_RATE_LIMIT=0）"
    return 0
  fi
  if [[ -z "${NODE_ID:-}" ]]; then
    warn "节点 ID 为空，跳过端口限速同步安装"
    return 0
  fi
  command -v tc >/dev/null 2>&1 || { warn "缺少 tc(iproute2)，跳过端口限速同步"; return 0; }
  command -v iptables >/dev/null 2>&1 || { warn "缺少 iptables，跳过端口限速同步"; return 0; }

  cat > "${FRPS_DIR}/rate-limit.env" <<EOF
PANEL_URL=${PANEL_URL}
FML_SETUP_KEY=${SETUP_KEY}
FML_RATE_LIMIT_NODE_ID=${NODE_ID}
FML_RATE_LIMIT_IFACE=${FML_RATE_LIMIT_IFACE:-}
EOF
  chmod 600 "${FRPS_DIR}/rate-limit.env"

  cat > /usr/local/sbin/fml-sync-port-rate-limits <<'SYNC_SCRIPT'
#!/usr/bin/env bash
set -Eeuo pipefail
ENV_FILE="${ENV_FILE:-}"
PANEL_URL="${PANEL_URL:-}"
FML_SETUP_KEY="${FML_SETUP_KEY:-}"
IFACE="${FML_RATE_LIMIT_IFACE:-}"
NODE_ID="${FML_RATE_LIMIT_NODE_ID:-}"
DRY_RUN="${DRY_RUN:-0}"
CLEAR="${CLEAR:-0}"
CHAIN="FML_RATE_LIMIT"
MARK_BASE="${FML_RATE_LIMIT_MARK_BASE:-42000}"
CLASS_BASE="${FML_RATE_LIMIT_CLASS_BASE:-4200}"
QDISC_HANDLE="${FML_RATE_LIMIT_QDISC_HANDLE:-42}"
DEFAULT_CLASS="${FML_RATE_LIMIT_DEFAULT_CLASS:-9999}"
DEFAULT_RATE="${FML_RATE_LIMIT_DEFAULT_RATE:-10000mbit}"
FORCE="${FML_RATE_LIMIT_FORCE:-0}"
log(){ printf '\033[1;34m[rate-limit]\033[0m %s\n' "$*"; }
warn(){ printf '\033[1;33m[rate-limit] WARN:\033[0m %s\n' "$*"; }
err(){ printf '\033[1;31m[rate-limit] ERROR:\033[0m %s\n' "$*" >&2; }
run(){ if [[ "$DRY_RUN" == "1" ]]; then printf '+ '; printf '%q ' "$@"; printf '\n'; else "$@"; fi; }
need_cmd(){ command -v "$1" >/dev/null 2>&1 || { err "缺少命令：$1"; exit 1; }; }
load_env(){ if [[ -n "$ENV_FILE" && -f "$ENV_FILE" ]]; then set -a; . "$ENV_FILE"; set +a; fi; }
detect_iface(){ if [[ -n "$IFACE" ]]; then return 0; fi; IFACE="$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')"; [[ -n "$IFACE" ]] || IFACE="$(ip -o -4 route show default 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')"; [[ -n "$IFACE" ]] || { err "无法自动识别出口网卡，请设置 FML_RATE_LIMIT_IFACE=eth0"; exit 1; }; }
api_url(){ local url="${PANEL_URL%/}/api/host/port-rate-rules"; if [[ -n "$NODE_ID" ]]; then url="${url}?node_id=${NODE_ID}"; fi; printf '%s' "$url"; }
fetch_rules(){ local url tmp; url="$(api_url)"; tmp="$(mktemp)"; if ! curl -fsS --connect-timeout 5 --max-time 20 -H "X-FML-Setup-Key: ${FML_SETUP_KEY}" "$url" -o "$tmp"; then rm -f "$tmp"; err "拉取限速规则失败：$url"; exit 1; fi; python3 - "$tmp" <<'PY'
import json, sys
path=sys.argv[1]
data=json.load(open(path,'r',encoding='utf-8'))
if not data.get('ok'): raise SystemExit(data.get('error') or 'API returned ok=false')
for r in data.get('rules') or []:
    port=int(r.get('port') or 0); proto=str(r.get('protocol') or 'tcp').lower(); rate=int(r.get('rate_kbit') or 0)
    if port>0 and proto in {'tcp','udp'} and rate>0: print(f'{port}\t{proto}\t{rate}')
PY
rm -f "$tmp"; }
clear_rules(){ run iptables -t mangle -D OUTPUT -j "$CHAIN" 2>/dev/null || true; run iptables -t mangle -F "$CHAIN" 2>/dev/null || true; run iptables -t mangle -X "$CHAIN" 2>/dev/null || true; if tc qdisc show dev "$IFACE" 2>/dev/null | grep -q "qdisc htb ${QDISC_HANDLE}:"; then run tc qdisc del dev "$IFACE" root 2>/dev/null || true; fi; }
guard_existing_qdisc(){ local line; line="$(tc qdisc show dev "$IFACE" 2>/dev/null | awk '$0 ~ / root / {print; exit}')"; [[ -z "$line" ]] && return 0; if grep -q "qdisc htb ${QDISC_HANDLE}:" <<< "$line"; then return 0; fi; if [[ "$FORCE" == "1" ]]; then warn "将覆盖现有 root qdisc：$line"; return 0; fi; if grep -Eq 'qdisc (fq_codel|pfifo_fast|noqueue|mq) ' <<< "$line"; then warn "将替换系统默认 root qdisc：$line"; return 0; fi; err "检测到已有自定义 root qdisc，默认不覆盖：$line；如确认可覆盖，设置 FML_RATE_LIMIT_FORCE=1"; exit 1; }
ensure_base(){ guard_existing_qdisc; modprobe sch_htb 2>/dev/null || true; modprobe cls_fw 2>/dev/null || true; run iptables -t mangle -N "$CHAIN" 2>/dev/null || true; run iptables -t mangle -F "$CHAIN"; if ! iptables -t mangle -C OUTPUT -j "$CHAIN" >/dev/null 2>&1; then run iptables -t mangle -A OUTPUT -j "$CHAIN"; fi; run tc qdisc replace dev "$IFACE" root handle "${QDISC_HANDLE}:" htb default "$DEFAULT_CLASS"; run tc class replace dev "$IFACE" parent "${QDISC_HANDLE}:" classid "${QDISC_HANDLE}:${DEFAULT_CLASS}" htb rate "$DEFAULT_RATE" ceil "$DEFAULT_RATE"; }
apply_rules(){ local rules count=0 idx=1; rules="$(fetch_rules)"; if [[ -z "$rules" ]]; then clear_rules; log "没有需要应用的端口速率策略；已清空 ${CHAIN} 规则。"; return 0; fi; ensure_base; while IFS=$'\t' read -r port proto rate_kbit; do [[ -n "$port" ]] || continue; local mark classid; mark=$((MARK_BASE+idx)); classid=$((CLASS_BASE+idx)); run tc class replace dev "$IFACE" parent "${QDISC_HANDLE}:" classid "${QDISC_HANDLE}:${classid}" htb rate "${rate_kbit}kbit" ceil "${rate_kbit}kbit"; run tc filter replace dev "$IFACE" protocol ip parent "${QDISC_HANDLE}:" prio 10 handle "$mark" fw flowid "${QDISC_HANDLE}:${classid}"; if [[ "$proto" == "tcp" ]]; then run iptables -t mangle -A "$CHAIN" -p tcp --sport "$port" -j MARK --set-mark "$mark"; else run iptables -t mangle -A "$CHAIN" -p udp --sport "$port" -j MARK --set-mark "$mark"; fi; count=$((count+1)); idx=$((idx+1)); done <<< "$rules"; log "已应用 ${count} 条端口速率策略：iface=${IFACE}, node_id=${NODE_ID}"; }
main(){ [[ "$(id -u)" == "0" ]] || { err "请用 root 执行"; exit 1; }; need_cmd curl; need_cmd python3; need_cmd ip; need_cmd tc; need_cmd iptables; load_env; [[ -n "$PANEL_URL" ]] || { err "缺少 PANEL_URL"; exit 1; }; [[ -n "$FML_SETUP_KEY" ]] || { err "缺少 FML_SETUP_KEY"; exit 1; }; detect_iface; if [[ "$CLEAR" == "1" ]]; then clear_rules; log "已清理端口速率策略"; return 0; fi; apply_rules; }
main "$@"
SYNC_SCRIPT
  chmod 0755 /usr/local/sbin/fml-sync-port-rate-limits

  cat > "/etc/systemd/system/fml-port-rate-limit-${NODE_SLUG}.service" <<EOF
[Unit]
Description=Sync frp-manager-lite port rate limits for node ${NODE_NAME}
After=network-online.target ${SERVICE_NAME}.service
Wants=network-online.target

[Service]
Type=oneshot
Environment=ENV_FILE=${FRPS_DIR}/rate-limit.env
EnvironmentFile=${FRPS_DIR}/rate-limit.env
ExecStart=/usr/local/sbin/fml-sync-port-rate-limits
EOF

  cat > "/etc/systemd/system/fml-port-rate-limit-${NODE_SLUG}.timer" <<EOF
[Unit]
Description=Run frp-manager-lite port rate-limit sync for node ${NODE_NAME}

[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s
Unit=fml-port-rate-limit-${NODE_SLUG}.service

[Install]
WantedBy=timers.target
EOF

  systemctl daemon-reload
  systemctl enable --now "fml-port-rate-limit-${NODE_SLUG}.timer"
  systemctl start "fml-port-rate-limit-${NODE_SLUG}.service" || warn "端口限速首次同步失败，可查看：journalctl -u fml-port-rate-limit-${NODE_SLUG}.service -n 80"
  log "端口限速同步已启用：fml-port-rate-limit-${NODE_SLUG}.timer"
}

install_node_agent() {
  local agent_dir="/opt/fml-agent"
  local agent_py="${agent_dir}/fml-agent.py"
  local agent_cfg="/etc/fml-agent.json"
  local svc_name="fml-agent-${NODE_SLUG}"
  command -v python3 >/dev/null 2>&1 || { warn "缺少 python3，跳过 fml-agent 安装"; return 0; }
  mkdir -p "$agent_dir" /var/lib/fml-agent
  # agent 脚本：优先从面板下载（与面板同版本）——取不到时跳过
  if ! curl -fsSL --connect-timeout 8 --max-time 20 "${PANEL_URL%/}/fml-agent.py" -o "$agent_py" 2>/dev/null; then
    warn "下载 fml-agent.py 失败（跳过 agent 安装，稍后可重跑本脚本）"; rm -f "$agent_py"; return 0
  fi
  chmod 0755 "$agent_py"
  FML_AGENT_CFG_PATH="$agent_cfg" FML_AGENT_PANEL="$PANEL_URL" FML_AGENT_NODE_ID="$NODE_ID" \
  FML_AGENT_TOKEN="$FRPS_TOKEN" FML_AGENT_FRPS_DIR="$FRPS_DIR" FML_AGENT_CONFIG_PATH="$CONFIG_PATH" \
  FML_AGENT_SERVICE="$SERVICE_NAME" python3 - <<'PYEOF'
import json, os
cfg = {
  "panel_url": os.environ["FML_AGENT_PANEL"],
  "node_id": int(os.environ.get("FML_AGENT_NODE_ID") or 0),
  "token": os.environ["FML_AGENT_TOKEN"],
  "interval": 30,
  "frps_dir": os.environ["FML_AGENT_FRPS_DIR"],
  "config_path": os.environ["FML_AGENT_CONFIG_PATH"],
  "service": os.environ["FML_AGENT_SERVICE"],
}
open(os.environ["FML_AGENT_CFG_PATH"], "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False, indent=2))
PYEOF
  chmod 0600 "$agent_cfg"
  cat > "/etc/systemd/system/${svc_name}.service" <<EOF
[Unit]
Description=fml-agent for frp-manager-lite node ${NODE_NAME}
After=network-online.target ${SERVICE_NAME}.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/env python3 ${agent_py}
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable "${svc_name}" >/dev/null 2>&1 || true
  systemctl restart "${svc_name}" || warn "fml-agent 启动失败，可查看：journalctl -u ${svc_name} -n 30"
  log "fml-agent 已安装并启动：${svc_name}（面板改配置后约 30 秒内自动同步 frps）"
}

install_node_agent

# ── 完成 ────────────────────────────────────────────────────

echo ''
echo -e "${GREEN}  ╔══════════════════════════════════════╗${NC}"
echo -e "${GREEN}  ║   🎉 节点 ${NODE_NAME} 添加完成！  ║${NC}"
echo -e "${GREEN}  ╚══════════════════════════════════════╝${NC}"
echo ''
echo "  节点名称：    ${NODE_NAME}"
echo "  地区：        ${REGION}"
echo "  公网 IP：     ${SERVER_IP}"
echo "  frps 端口：   ${FRPS_BIND_PORT}"
echo "  端口池：      ${PORT_START} - ${PORT_END}（${PORT_COUNT} 个）"
echo "  仪表盘：      ${DASHBOARD_URL}"
echo "  仪表盘用户：  ${FRPS_DASHBOARD_USER}"
echo "  仪表盘密码：  ${FRPS_DASHBOARD_PWD}"
echo ''
echo -e "${YELLOW}  ⚠️  防火墙提醒：请放行以下端口${NC}"
echo "     TCP ${FRPS_BIND_PORT}  — frps 通信"
echo "     TCP ${PORT_START}-${PORT_END}  — 用户隧道"
echo "     TCP ${FRPS_DASHBOARD_PORT}  — 仪表盘（建议仅内网）"
echo ''
echo "  管理命令："
echo "    systemctl start ${SERVICE_NAME}    启动"
echo "    systemctl stop ${SERVICE_NAME}     停止"
echo "    systemctl restart ${SERVICE_NAME}  重启"
echo "    systemctl status ${SERVICE_NAME}   状态"
echo "    journalctl -u ${SERVICE_NAME} -f   日志"
echo "    systemctl status fml-port-rate-limit-${NODE_SLUG}.timer  端口限速同步"
echo "    DRY_RUN=1 ENV_FILE=${FRPS_DIR}/rate-limit.env /usr/local/sbin/fml-sync-port-rate-limits  限速预览"
echo ''
