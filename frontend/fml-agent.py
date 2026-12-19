#!/usr/bin/env python3
"""fml-agent — 节点侧守护进程：向面板拉取期望 frps 配置并同步本地 frps.toml / 重启 frps，同时上报运行状态。

用法：fml-agent --panel URL --node-id N --token T [--interval 30]
配置写在 /etc/fml-agent.json（脚本由 add-frps-node.sh 安装 systemd 服务时生成）。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

DEFAULTS = {
    "panel_url": "",
    "node_id": 0,
    "token": "",
    "interval": 30,
    "frps_dir": "/opt/frps",
    "config_path": "/opt/frps/frps.toml",
    "service": "frps",
    "panel_host_port": "",
}
STATE_FILE = "/var/lib/fml-agent/state.json"
MAX_TOML_BACKUPS = 5


def log(msg):
    print(f"[fml-agent] {msg}", flush=True)


def load_config():
    cfg = dict(DEFAULTS)
    path = os.environ.get("FML_AGENT_CONFIG", "/etc/fml-agent.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    if os.environ.get("FML_AGENT_PANEL"):
        cfg["panel_url"] = os.environ["FML_AGENT_PANEL"]
    if os.environ.get("FML_AGENT_NODE_ID"):
        cfg["node_id"] = int(os.environ["FML_AGENT_NODE_ID"])
    if os.environ.get("FML_AGENT_TOKEN"):
        cfg["token"] = os.environ["FML_AGENT_TOKEN"]
    return cfg


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except Exception:
        pass


def http_json(url, payload=None, timeout=10):
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def toml_quote(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_frps_toml(cfg, existing_text=""):
    """在保留本机私有设置（dashboard/TLS/transport/httpPlugins）的前提下重写可同步字段。
    做法：已有文件里按段删除已知可同步字段的行，再在顶部插入新的值；无旧文件时生成完整模板。"""
    sync_keys = ("bindAddr", "bindPort", "kcpBindPort", "vhostHTTPPort", "vhostHTTPSPort", "auth.method", "auth.token")
    lines = existing_text.splitlines() if existing_text else []
    kept = []
    for ln in lines:
        stripped = ln.strip()
        # 删除可同步字段（含 allowPorts 数组块及其注释行由后面统一追加）
        if any(stripped.startswith(k + " ") or stripped.startswith(k + "=") or stripped.startswith(k + " =") for k in sync_keys):
            continue
        kept.append(ln)
    # 去掉旧 allowPorts 块
    out = []
    i = 0
    while i < len(kept):
        s = kept[i].strip()
        if s.startswith("allowPorts"):
            # 跳过直到闭合 ] 的行
            while i < len(kept) and "]" not in kept[i]:
                i += 1
            i += 1
            continue
        out.append(kept[i])
        i += 1
    head = []
    if not existing_text:
        head.append("# fml-agent 生成的 frps 配置")
        head.append('bindAddr = "0.0.0.0"')
    head.append(f"bindPort = {int(cfg['bindPort'])}")
    head.append(f"kcpBindPort = {int(cfg['bindPort'])}")
    if cfg.get("vhostHTTPPort"):
        head.append(f"vhostHTTPPort = {int(cfg['vhostHTTPPort'])}")
    if cfg.get("vhostHTTPSPort"):
        head.append(f"vhostHTTPSPort = {int(cfg['vhostHTTPSPort'])}")
    head.append("")
    head.append('auth.method = "token"')
    head.append(f"auth.token = {toml_quote(cfg.get('authToken', ''))}")
    head.append("")
    head.append("allowPorts = [")
    head.append(f"  {{ start = {int(cfg['portStart'])}, end = {int(cfg['portEnd'])} }}")
    head.append("]")
    body = "\n".join(out).strip("\n")
    return "\n".join(head + ["", body]) + "\n"


def find_frps_bin(frps_dir):
    cand = os.path.join(frps_dir, "frps")
    return cand if os.path.isfile(cand) and os.access(cand, os.X_OK) else ""


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, text=True)
        return p.returncode, p.stdout.strip()
    except Exception as e:
        return 1, str(e)


def detect_frps_service(suggested, frps_dir):
    """定位本机 frps 的 systemd 单元名：优先用配置值，不存在时探测。"""
    cands = []
    if suggested:
        cands.append(str(suggested))
    cands += ["frps", "frps.service"]
    try:
        for pid in (d for d in os.listdir("/proc") if d.isdigit()):
            try:
                cg = open(f"/proc/{pid}/cgroup").read()
            except Exception:
                continue
            for part in cg.replace("\n", "/").split("/"):
                part = part.strip()
                if part.endswith(".service") and "frps" in part.lower() and part not in cands:
                    cands.append(part)
    except Exception:
        pass
    for obj in ("frps.service", "frps"):
        if obj not in cands:
            cands.append(obj)
    for name in cands:
        code, _ = run(["systemctl", "status", name], timeout=8)
        if code in (0, 3):
            return name
        code, _ = run(["systemctl", "is-active", "--quiet", name], timeout=8)
        if code in (0, 3):
            return name
    return str(suggested or "frps")


def verify_config(frps_bin, path):
    if not frps_bin:
        return True, ""
    code, out = run([frps_bin, "verify", "-c", path], timeout=15)
    if code == 0:
        return True, out
    # 老版本 frp 没有 verify 子命令时会报 unknown command：视为无法校验
    if "unknown command" in out.lower() or "unknown flag" in out.lower() or "flag provided" in out.lower():
        return True, ""
    return False, out


def apply_config(cfg, state):
    """把期望配置写入 frps.toml；有变化才写，写入前备份，校验失败回滚。返回 (changed, error)。"""
    config_path = state.get("config_path") or cfg.get("config_path") or DEFAULTS["config_path"]
    frps_dir = state.get("frps_dir") or cfg.get("frps_dir") or DEFAULTS["frps_dir"]
    service = state.get("service") or cfg.get("service") or DEFAULTS["service"]
    service = detect_frps_service(service, frps_dir)
    state["service"] = service
    # 优先本地记录的路径（install 时探测到的实际位置）
    old_text = ""
    if os.path.isfile(config_path):
        try:
            old_text = open(config_path, "r", encoding="utf-8").read()
        except Exception:
            old_text = ""
    new_text = render_frps_toml(cfg, old_text)
    if new_text == old_text:
        return False, ""
    frps_bin = find_frps_bin(frps_dir)
    # 校验新文本（写到临时文件）
    tmp = config_path + ".fml-new"
    try:
        os.makedirs(os.path.dirname(config_path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_text)
        ok, msg = verify_config(frps_bin, tmp)
        if not ok:
            os.unlink(tmp)
            return False, f"配置校验失败：{msg[:200]}"
        # 备份旧配置（滚动 5 份）
        if os.path.isfile(config_path):
            for i in range(MAX_TOML_BACKUPS - 1, 0, -1):
                old_b = f"{config_path}.bak{i}"
                new_b = f"{config_path}.bak{i + 1}"
                if os.path.isfile(old_b):
                    shutil.move(old_b, new_b)
            shutil.copy2(config_path, f"{config_path}.bak1")
        shutil.move(tmp, config_path)
    except Exception as e:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        return False, f"写入配置失败：{e}"
    # 重启 frps 服务（systemd 优先；否则尝试进程重启由 systemd 之外方式不支持 → 报错）
    code, out = run(["systemctl", "restart", service], timeout=30)
    if code != 0:
        alt = detect_frps_service(DEFAULTS["service"], frps_dir)
        if alt != service:
            service = alt
            state["service"] = alt
            code, out = run(["systemctl", "restart", service], timeout=30)
    if code != 0:
        # 回滚配置并再次重启
        if os.path.isfile(f"{config_path}.bak1"):
            try:
                shutil.copy2(f"{config_path}.bak1", config_path)
            except Exception:
                pass
            run(["systemctl", "restart", service], timeout=30)
        return False, f"重启 {service} 失败：{out[:200]}"
    return True, ""


def collect_report(frps_dir, service):
    rep = {"frps_running": False, "frps_version": "", "hostname": os.uname().nodename, "load": None,
           "memory": None, "listening_ports": [], "uptime_seconds": None}
    try:
        rep["hostname"] = os.uname().nodename
        rep["uptime_seconds"] = int(float(open("/proc/uptime").read().split()[0]))
        rep["load"] = os.getloadavg()[0]
        mem = {}
        for ln in open("/proc/meminfo"):
            k, v = ln.split(":", 1)
            mem[k] = int(v.strip().split()[0])
        rep["memory"] = {"total_mb": round(mem.get("MemTotal", 0) / 1024), "available_mb": round(mem.get("MemAvailable", 0) / 1024)}
    except Exception:
        pass
    frps_bin = find_frps_bin(frps_dir)
    if frps_bin:
        code, out = run([frps_bin, "--version"], timeout=8)
        if code == 0:
            m = re.search(r"([0-9]+\.[0-9]+\.[0-9]+)", out)
            if m:
                rep["frps_version"] = m.group(1)
    svc = detect_frps_service(service, frps_dir)
    code, _ = run(["systemctl", "is-active", "--quiet", svc], timeout=8)
    rep["frps_running"] = (code == 0)
    # 监听端口
    try:
        code, out = run(["ss", "-ltnH"], timeout=8)
        if code == 0:
            ports = set()
            for ln in out.splitlines():
                parts = ln.split()
                if len(parts) >= 4:
                    addr = parts[3]
                    if ":" in addr:
                        try:
                            ports.add(int(addr.rsplit(":", 1)[1]))
                        except Exception:
                            pass
            rep["listening_ports"] = sorted(ports)[:60]
    except Exception:
        pass
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="只跑一轮（调试用）")
    ap.add_argument("--interval", type=int, default=0)
    args = ap.parse_args()
    cfg = load_config()
    if not cfg["panel_url"] or not cfg["node_id"] or not cfg["token"]:
        log("缺少 panel_url/node_id/token，退出")
        return 2
    interval = args.interval or int(cfg.get("interval") or 30)
    interval = max(5, min(3600, interval))
    state = load_state()
    log(f"启动：panel={cfg['panel_url']} node={cfg['node_id']} interval={interval}s config={state.get('config_path') or cfg['config_path']}")
    while True:
        t0 = time.time()
        cfg_err = ""
        cfg_synced = False
        try:
            base = cfg["panel_url"].rstrip("/")
            q = urllib.parse.urlencode({"node_id": cfg["node_id"], "token": cfg["token"]})
            res = http_json(f"{base}/api/node-agent/config?{q}", timeout=10)
            if not res.get("ok"):
                log(f"拉取配置失败：{res.get('error')}")
            else:
                desired = res.get("config") or {}
                changed, cfg_err = apply_config(desired, state)
                cfg_synced = not cfg_err
                if changed:
                    log(f"已同步 frps 配置并重启（{state.get('service') or desired.get('service') or 'frps'}）")
                elif cfg_err:
                    log(f"配置同步失败：{cfg_err}")
                state["config_path"] = state.get("config_path") or cfg.get("config_path") or DEFAULTS["config_path"]
        except Exception as e:
            cfg_err = f"连接面板失败：{e}"
            log(cfg_err)
        try:
            rep = collect_report(state.get("frps_dir") or cfg.get("frps_dir") or DEFAULTS["frps_dir"],
                                 state.get("service") or cfg.get("service") or DEFAULTS["service"])
            payload = {
                "node_id": cfg["node_id"], "token": cfg["token"],
                "agent_version": "1.0.0",
                "config_synced": cfg_synced, "config_error": cfg_err,
                **rep,
            }
            base = cfg["panel_url"].rstrip("/")
            http_json(f"{base}/api/node-agent/report", payload, timeout=10)
        except Exception as e:
            log(f"上报失败：{e}")
        if args.once:
            return 0
        time.sleep(max(2, interval - (time.time() - t0)))


if __name__ == "__main__":
    sys.exit(main())
