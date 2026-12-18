#!/usr/bin/env python3
"""fml-frpc-agent — 用户侧守护进程：向面板拉取 frpc 期望配置（隧道列表），有变化时重写 frpc.toml 并重启 frpc。

用法：fml-frpc-agent [--once] [--interval 30]
配置写在 /etc/fml-frpc-agent.json（由 deploy-frpc.sh 安装 systemd 服务时生成）。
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
    "token": "",          # 用户面板 token（长期有效）
    "plan_id": 0,          # 0=全部实例；>0=指定实例
    "node_id": 0,          # 0=用户当前节点
    "interval": 30,
    "config_path": "/etc/frp/frpc.toml",
    "service": "frpc",
    "frpc_bin": "/usr/local/bin/frpc",
}
STATE_FILE = "/var/lib/fml-frpc-agent/state.json"
MAX_BACKUPS = 5


def log(msg):
    print(f"[fml-frpc-agent] {msg}", flush=True)


def load_config():
    cfg = dict(DEFAULTS)
    path = os.environ.get("FML_FRPC_AGENT_CONFIG", "/etc/fml-frpc-agent.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    for env, key in (("FML_FRPC_AGENT_PANEL", "panel_url"), ("FML_FRPC_AGENT_TOKEN", "token")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    if os.environ.get("FML_FRPC_AGENT_PLAN_ID"):
        cfg["plan_id"] = int(os.environ["FML_FRPC_AGENT_PLAN_ID"])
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


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, text=True)
        return p.returncode, p.stdout.strip()
    except Exception as e:
        return 1, str(e)


def verify_frpc(frpc_bin, path):
    if not frpc_bin or not os.path.isfile(frpc_bin):
        return True, ""
    code, out = run([frpc_bin, "verify", "-c", path], timeout=15)
    if code == 0:
        return True, ""
    if "unknown command" in out.lower() or "unknown flag" in out.lower() or "flag provided" in out.lower():
        return True, ""
    return False, out


def restart_frpc(service):
    if shutil.which("systemctl"):
        code, out = run(["systemctl", "restart", service], timeout=30)
        if code == 0:
            return True, ""
        return False, out[:200]
    if shutil.which("rc-service"):
        code, out = run(["rc-service", service, "restart"], timeout=30)
        return code == 0, out[:200]
    return False, "未找到 systemctl/rc-service，无法重启 frpc"


def apply_config(text, cfg, state):
    """写入 frpc.toml 并重启；有变化才操作，失败回滚。返回 (changed, error)。"""
    path = state.get("config_path") or cfg.get("config_path") or DEFAULTS["config_path"]
    service = state.get("service") or cfg.get("service") or DEFAULTS["service"]
    frpc_bin = state.get("frpc_bin") or cfg.get("frpc_bin") or DEFAULTS["frpc_bin"]
    old = ""
    try:
        if os.path.isfile(path):
            old = open(path, "r", encoding="utf-8").read()
    except Exception:
        old = ""
    if text == old:
        return False, ""
    tmp = path + ".fml-new"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        ok, msg = verify_frpc(frpc_bin, tmp)
        if not ok:
            os.unlink(tmp)
            return False, f"配置校验失败：{msg[:200]}"
        if os.path.isfile(path):
            for i in range(MAX_BACKUPS - 1, 0, -1):
                b_old, b_new = f"{path}.bak{i}", f"{path}.bak{i + 1}"
                if os.path.isfile(b_old):
                    shutil.move(b_old, b_new)
            shutil.copy2(path, f"{path}.bak1")
        shutil.move(tmp, path)
    except Exception as e:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        return False, f"写入配置失败：{e}"
    ok, err = restart_frpc(service)
    if not ok:
        try:
            if os.path.isfile(f"{path}.bak1"):
                shutil.copy2(f"{path}.bak1", path)
            restart_frpc(service)
        except Exception:
            pass
        return False, f"重启 {service} 失败：{err}"
    return True, ""


def collect_report(cfg, state):
    rep = {
        "frpc_running": False,
        "frpc_version": "",
        "hostname": os.uname().nodename,
        "config_path": state.get("config_path") or cfg.get("config_path") or DEFAULTS["config_path"],
    }
    frpc_bin = state.get("frpc_bin") or cfg.get("frpc_bin") or DEFAULTS["frpc_bin"]
    if frpc_bin and os.path.isfile(frpc_bin):
        code, out = run([frpc_bin, "--version"], timeout=8)
        if code == 0:
            m = re.search(r"([0-9]+\.[0-9]+\.[0-9]+)", out)
            if m:
                rep["frpc_version"] = m.group(1)
    service = state.get("service") or cfg.get("service") or DEFAULTS["service"]
    if shutil.which("systemctl"):
        code, _ = run(["systemctl", "is-active", "--quiet", service], timeout=8)
        rep["frpc_running"] = (code == 0)
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=0)
    args = ap.parse_args()
    cfg = load_config()
    if not cfg["panel_url"] or not cfg["token"]:
        log("缺少 panel_url/token，退出")
        return 2
    interval = args.interval or int(cfg.get("interval") or 30)
    interval = max(5, min(3600, interval))
    state = load_state()
    log(f"启动：panel={cfg['panel_url']} plan={cfg.get('plan_id')} interval={interval}s")
    while True:
        t0 = time.time()
        cfg_err = ""
        cfg_synced = False
        try:
            base = cfg["panel_url"].rstrip("/")
            q = urllib.parse.urlencode({"token": cfg["token"], "plan_id": cfg.get("plan_id", 0), "node_id": cfg.get("node_id", 0)})
            res = http_json(f"{base}/api/frpc-agent/config?{q}", timeout=10)
            if not res.get("ok"):
                cfg_err = str(res.get("error") or "拉取配置失败")
                log(cfg_err)
            else:
                text = res.get("config") or ""
                desired_ver = res.get("frpc_version") or ""
                if desired_ver:
                    state["desired_frpc_version"] = desired_ver
                changed, cfg_err = apply_config(text, cfg, state)
                cfg_synced = not cfg_err
                if changed:
                    log(f"已同步 frpc 配置并重启 {state.get('service') or cfg.get('service') or 'frpc'}")
                elif cfg_err:
                    log(f"配置同步失败：{cfg_err}")
        except Exception as e:
            cfg_err = f"连接面板失败：{e}"
            log(cfg_err)
        try:
            rep = collect_report(cfg, state)
            base = cfg["panel_url"].rstrip("/")
            http_json(f"{base}/api/frpc-agent/report", {
                "token": cfg["token"], "agent_version": "1.0.0", "plan_id": cfg.get("plan_id", 0),
                "interval": interval, "config_synced": cfg_synced, "config_error": cfg_err, **rep,
            }, timeout=10)
        except Exception as e:
            log(f"上报失败：{e}")
        if args.once:
            return 0
        time.sleep(max(2, interval - (time.time() - t0)))


if __name__ == "__main__":
    sys.exit(main())
