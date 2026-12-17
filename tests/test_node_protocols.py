"""节点级协议白名单单测：sqlite 迁移、协议/vhost 校验、隧道拦截、新旧节点。"""
import json
import os
import socket
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_TMP = Path(tempfile.mkdtemp(prefix="fml-proto-test-"))
os.environ.setdefault("FML_DB", str(_TMP / "app.sqlite3"))
os.environ.setdefault("FML_LICENSE_FILE", str(_TMP / "license.json"))

import app as fml  # noqa: E402

OLD_NODES_SQL = """
CREATE TABLE IF NOT EXISTS nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    region TEXT NOT NULL DEFAULT '默认地区',
    name TEXT NOT NULL UNIQUE,
    server_addr TEXT NOT NULL,
    server_port INTEGER NOT NULL DEFAULT 7000,
    auth_token TEXT NOT NULL,
    port_start INTEGER NOT NULL,
    port_end INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
)
"""
TUNNELS_SQL = "CREATE TABLE IF NOT EXISTS tunnels (id INTEGER PRIMARY KEY, node_id INTEGER, proxy_type TEXT, remote_port INTEGER DEFAULT 0)"


def tmp_db(name: str) -> sqlite3.Connection:
    path = _TMP / name
    for suffix in ("", "-wal", "-shm"):
        try:
            (Path(str(path) + suffix)).unlink()
        except FileNotFoundError:
            pass
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


class NormalizeProtocols(unittest.TestCase):
    def test_plain_list_sorted_by_canonical_order(self):
        self.assertEqual(fml.normalize_node_protocols(["udp", "tcp"], 0, 0), ["tcp", "udp"])

    def test_comma_string(self):
        self.assertEqual(fml.normalize_node_protocols("tcp, https", 0, 443), ["tcp", "https"])

    def test_empty_rejected(self):
        with self.assertRaises(ValueError):
            fml.normalize_node_protocols([], 0, 0)

    def test_http_requires_vhost_http_port(self):
        with self.assertRaises(ValueError):
            fml.normalize_node_protocols(["tcp", "http"], 0, 0)
        self.assertEqual(fml.normalize_node_protocols(["tcp", "http"], 80, 0), ["tcp", "http"])

    def test_tcpmux_requires_vhost_http_port(self):
        with self.assertRaises(ValueError):
            fml.normalize_node_protocols(["tcpmux"], 0, 0)

    def test_https_requires_vhost_https_port(self):
        with self.assertRaises(ValueError):
            fml.normalize_node_protocols(["https"], 80, 0)
        self.assertEqual(fml.normalize_node_protocols(["https"], 0, 443), ["https"])

    def test_unknown_values_dropped(self):
        self.assertEqual(fml.normalize_node_protocols(["tcp", "xxx"], 0, 0), ["tcp"])


class VhostPortValidation(unittest.TestCase):
    def test_bind_port_collision(self):
        with self.assertRaises(ValueError):
            fml.validate_node_vhost_ports(7000, 20000, 20199, 7000, 0)

    def test_pool_overlap(self):
        with self.assertRaises(ValueError):
            fml.validate_node_vhost_ports(7000, 20000, 20199, 20001, 0)

    def test_mutual_equality(self):
        with self.assertRaises(ValueError):
            fml.validate_node_vhost_ports(7000, 20000, 20199, 80, 80)

    def test_valid_combo(self):
        fml.validate_node_vhost_ports(7000, 20000, 20199, 80, 443)


class NodeProtocolsOf(unittest.TestCase):
    def test_empty_falls_back_to_default(self):
        self.assertEqual(fml.node_protocols_of({"protocols": ""}), ["tcp", "udp"])

    def test_json_roundtrip(self):
        self.assertEqual(fml.node_protocols_of({"protocols": json.dumps(["tcp", "stcp"])}), ["tcp", "stcp"])

    def test_invalid_json_falls_back(self):
        self.assertEqual(fml.node_protocols_of({"protocols": "not json"}), ["tcp", "udp"])

    def test_missing_column_falls_back(self):
        self.assertEqual(fml.node_protocols_of({}), ["tcp", "udp"])


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.conn = tmp_db("migration.sqlite3")
        self.conn.execute(OLD_NODES_SQL)
        self.conn.execute(TUNNELS_SQL)
        self.conn.execute("INSERT INTO nodes(name, server_addr, auth_token, port_start, port_end, created_at) VALUES('old-1','1.2.3.4','token12',20000,20199,0)")
        self.conn.execute("INSERT INTO nodes(name, server_addr, auth_token, port_start, port_end, created_at) VALUES('old-2','1.2.3.5','token12',20000,20199,0)")
        self.conn.execute("INSERT INTO tunnels(node_id, proxy_type) VALUES(1,'http')")
        self.conn.execute("INSERT INTO tunnels(node_id, proxy_type) VALUES(1,'stcp')")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_columns_added_and_legacy_tunnels_merged(self):
        fml.ensure_default_node(self.conn)
        self.conn.commit()
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(nodes)").fetchall()}
        self.assertIn("protocols", cols)
        self.assertIn("vhost_http_port", cols)
        self.assertIn("vhost_https_port", cols)
        self.assertIn("vhost_pending", cols)
        p1 = json.loads(self.conn.execute("SELECT protocols FROM nodes WHERE id=1").fetchone()[0])
        p2 = json.loads(self.conn.execute("SELECT protocols FROM nodes WHERE id=2").fetchone()[0])
        # 老节点默认 tcp/udp；有存量 http/stcp 隧道的节点把在用协议并入，避免静默破坏
        self.assertEqual(p1, ["tcp", "udp", "http", "stcp"])
        self.assertEqual(p2, ["tcp", "udp"])

    def test_migration_idempotent(self):
        fml.ensure_default_node(self.conn)
        self.conn.commit()
        fml.ensure_default_node(self.conn)
        self.conn.commit()
        p1 = json.loads(self.conn.execute("SELECT protocols FROM nodes WHERE id=1").fetchone()[0])
        self.assertEqual(p1, ["tcp", "udp", "http", "stcp"])

    def test_no_tunnels_table_is_safe(self):
        conn = tmp_db("no-tunnels.sqlite3")
        conn.execute(OLD_NODES_SQL)
        conn.execute("INSERT INTO nodes(name, server_addr, auth_token, port_start, port_end, created_at) VALUES('solo','1.2.3.4','token12',20000,20199,0)")
        fml.ensure_default_node(conn)
        conn.commit()
        # 没有 tunnels 表时迁移跳过，protocols 保持空串，运行时回退 tcp/udp
        row = conn.execute("SELECT * FROM nodes WHERE id=1").fetchone()
        self.assertEqual(row["protocols"], "")
        self.assertEqual(fml.node_protocols_of(row), ["tcp", "udp"])
        conn.close()


def listen_port() -> tuple[int, socket.socket]:
    """在 127.0.0.1 起一个临时监听端口，返回（端口，套接字）。"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    return srv.getsockname()[1], srv


def closed_port() -> int:
    """拿到一个已释放（大概率无人监听）的端口。"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.close()
    return port


class VhostProbeSetTests(unittest.TestCase):
    """节点编辑时需要实测的 vhost 协议范围：新启用或换端口才探测，其余不碰。"""

    def test_newly_enabled_probed(self):
        need = fml.vhost_protocols_requiring_probe(["tcp", "udp"], ["tcp", "http"], 0, 80, 0, 0)
        self.assertEqual(need, ["http"])

    def test_kept_protocol_same_port_not_probed(self):
        need = fml.vhost_protocols_requiring_probe(["tcp", "http"], ["tcp", "http"], 80, 80, 0, 0)
        self.assertEqual(need, [])

    def test_kept_protocol_changed_port_probed(self):
        need = fml.vhost_protocols_requiring_probe(["tcp", "http"], ["tcp", "http"], 80, 8080, 0, 0)
        self.assertEqual(need, ["http"])

    def test_disabled_protocol_not_probed(self):
        need = fml.vhost_protocols_requiring_probe(["tcp", "http"], ["tcp"], 80, 80, 0, 0)
        self.assertEqual(need, [])

    def test_https_uses_https_port(self):
        need = fml.vhost_protocols_requiring_probe(["tcp", "https"], ["tcp", "https"], 80, 80, 443, 8443)
        self.assertEqual(need, ["https"])

    def test_http_and_tcpmux_share_port(self):
        need = fml.vhost_protocols_requiring_probe(["tcp"], ["tcp", "http", "tcpmux"], 0, 80, 0, 0)
        self.assertEqual(need, ["http", "tcpmux"])


class SettleAndEnforceTests(unittest.TestCase):
    """注册/编辑探测分流与硬门禁：拿真 socket 实测，不拿数字当监听。"""

    def setUp(self):
        self.port, self.srv = listen_port()
        self.dead = closed_port()

    def tearDown(self):
        self.srv.close()

    def test_settle_enables_listening_port(self):
        enabled, pending = fml.settle_requested_vhost_protocols("127.0.0.1", ["http", "tcpmux"], self.port, 0)
        self.assertEqual(enabled, ["http", "tcpmux"])
        self.assertEqual(pending, [])

    def test_settle_holds_unlistened_port_pending(self):
        enabled, pending = fml.settle_requested_vhost_protocols("127.0.0.1", ["http", "https"], self.dead, self.dead)
        self.assertEqual(enabled, [])
        self.assertEqual(pending, ["http", "https"])

    def test_settle_invalid_host_pending(self):
        enabled, pending = fml.settle_requested_vhost_protocols("", ["http"], 80, 0)
        self.assertEqual(pending, ["http"])

    def test_enforce_passes_when_listening(self):
        fml.enforce_vhost_protocols_ready("127.0.0.1", ["http"], self.port, 0)

    def test_enforce_raises_when_not_listening(self):
        with self.assertRaises(ValueError) as cm:
            fml.enforce_vhost_protocols_ready("127.0.0.1", ["http"], self.dead, 0)
        self.assertIn("暂不开放", str(cm.exception))
        self.assertIn("HTTP", str(cm.exception))

    def test_enforce_reports_invalid_host(self):
        with self.assertRaises(ValueError) as cm:
            fml.enforce_vhost_protocols_ready("", ["http"], 80, 0)
        self.assertIn("节点地址无效", str(cm.exception))


class PendingProtocolsTests(unittest.TestCase):
    def test_parse_json_list(self):
        self.assertEqual(fml.node_pending_protocols_of({"vhost_pending": json.dumps(["http", "tcpmux"])}), ["http", "tcpmux"])

    def test_parse_native_list(self):
        self.assertEqual(fml.node_pending_protocols_of({"vhost_pending": ["https"]}), ["https"])

    def test_empty_and_invalid(self):
        self.assertEqual(fml.node_pending_protocols_of({"vhost_pending": ""}), [])
        self.assertEqual(fml.node_pending_protocols_of({"vhost_pending": "not json"}), [])
        self.assertEqual(fml.node_pending_protocols_of({}), [])

    def test_unknown_values_dropped(self):
        self.assertEqual(fml.node_pending_protocols_of({"vhost_pending": json.dumps(["tcp", "xxx"])}), [])


class PromotionTests(unittest.TestCase):
    def setUp(self):
        self.conn = tmp_db("promotion.sqlite3")
        self.conn.execute(OLD_NODES_SQL)
        self.conn.execute(TUNNELS_SQL)
        fml.ensure_default_node(self.conn)
        self.conn.execute(
            "INSERT INTO nodes(name, server_addr, auth_token, port_start, port_end, created_at, protocols, vhost_http_port, vhost_https_port, vhost_pending) VALUES('n1','127.0.0.1','token12',20000,20199,0,?,80,443,?)",
            (json.dumps(["tcp", "udp"]), json.dumps(["http", "https"])),
        )
        self.row = self.conn.execute("SELECT * FROM nodes WHERE id=1").fetchone()
        self.node = fml.node_public(self.row)

    def tearDown(self):
        self.conn.close()

    def test_node_public_carries_pending(self):
        self.assertEqual(self.node["vhost_pending"], ["http", "https"])

    def test_promote_only_listening(self):
        port, srv = listen_port()
        try:
            self.node["vhost_http_port"] = port  # http 探得到；https 443 探不到
            promoted = fml.promote_node_pending_vhost(self.conn, self.node)
            self.assertEqual(promoted, ["http"])
            row = self.conn.execute("SELECT protocols, vhost_pending FROM nodes WHERE id=1").fetchone()
            self.assertEqual(json.loads(row["protocols"]), ["tcp", "udp", "http"])
            self.assertEqual(json.loads(row["vhost_pending"]), ["https"])
        finally:
            srv.close()

    def test_no_promotion_when_all_down(self):
        self.node["vhost_http_port"] = closed_port()
        self.node["vhost_https_port"] = closed_port()
        promoted = fml.promote_node_pending_vhost(self.conn, self.node)
        self.assertEqual(promoted, [])
        row = self.conn.execute("SELECT protocols, vhost_pending FROM nodes WHERE id=1").fetchone()
        self.assertEqual(json.loads(row["protocols"]), ["tcp", "udp"])
        self.assertEqual(json.loads(row["vhost_pending"]), ["http", "https"])

    def test_no_pending_is_noop(self):
        self.conn.execute("UPDATE nodes SET vhost_pending='' WHERE id=1")
        self.conn.commit()
        node = fml.node_public(self.conn.execute("SELECT * FROM nodes WHERE id=1").fetchone())
        self.assertEqual(fml.promote_node_pending_vhost(self.conn, node), [])


class EnforcementTests(unittest.TestCase):
    def setUp(self):
        self.conn = tmp_db("enforcement.sqlite3")
        self.conn.execute(OLD_NODES_SQL)
        self.conn.execute(TUNNELS_SQL)
        fml.ensure_default_node(self.conn)
        self.conn.execute(
            "INSERT INTO nodes(name, server_addr, auth_token, port_start, port_end, created_at, protocols) VALUES('n1','1.2.3.4','token12',20000,20199,0,?)",
            (json.dumps(["tcp", "stcp"]),),
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_allowed_protocol_passes(self):
        fml.ensure_node_protocol_allowed(self.conn, 1, "tcp")
        fml.ensure_node_protocol_allowed(self.conn, 1, "stcp")

    def test_disallowed_protocol_rejected(self):
        with self.assertRaises(fml.NodeProtocolNotAllowed):
            fml.ensure_node_protocol_allowed(self.conn, 1, "udp")

    def test_default_node_allows_tcp_udp_only(self):
        self.conn.execute("INSERT INTO nodes(name, server_addr, auth_token, port_start, port_end, created_at) VALUES('n2','1.2.3.4','token12',20000,20199,0)")
        self.conn.commit()
        fml.ensure_node_protocol_allowed(self.conn, 2, "tcp")
        fml.ensure_node_protocol_allowed(self.conn, 2, "udp")
        with self.assertRaises(fml.NodeProtocolNotAllowed):
            fml.ensure_node_protocol_allowed(self.conn, 2, "http")

    def test_in_use_protocols(self):
        self.conn.execute("INSERT INTO tunnels(node_id, proxy_type) VALUES(1,'stcp')")
        self.conn.execute("INSERT INTO tunnels(node_id, proxy_type) VALUES(1,'stcp')")
        self.conn.commit()
        self.assertEqual(fml.node_protocols_in_use(self.conn, 1), {"stcp"})

    def test_missing_node_is_no_op(self):
        fml.ensure_node_protocol_allowed(self.conn, 999, "http")


if __name__ == "__main__":
    unittest.main()
