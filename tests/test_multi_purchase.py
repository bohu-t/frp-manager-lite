"""同节点同套餐可买多份：每次购买都是独立 user_plans 实例、独立端口。"""
import sqlite3
import unittest
from test_node_protocols import fml


class MultiPurchaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, role TEXT, node_id INTEGER,
                               max_ports INTEGER DEFAULT 0, expires_at INTEGER DEFAULT 0,
                               traffic_limit_bytes INTEGER DEFAULT 0, bandwidth_limit_kbps INTEGER DEFAULT 0,
                               balance REAL DEFAULT 0);
            CREATE TABLE nodes(id INTEGER PRIMARY KEY, active INTEGER, protocols TEXT,
                               vhost_http_port INTEGER, vhost_https_port INTEGER);
            CREATE TABLE plans(id INTEGER PRIMARY KEY, billing_mode TEXT, active INTEGER, deleted INTEGER DEFAULT 0,
                               max_ports INTEGER, duration_days INTEGER, traffic_limit_bytes INTEGER,
                               bandwidth_limit_kbps INTEGER, price INTEGER, node_id INTEGER);
            CREATE TABLE orders(id INTEGER PRIMARY KEY, order_no TEXT, user_id INTEGER, plan_id INTEGER,
                                plan_name TEXT, amount REAL, max_ports INTEGER, duration_days INTEGER,
                                traffic_limit_bytes INTEGER, bandwidth_limit_kbps INTEGER, node_id INTEGER,
                                node_id_extra INTEGER);
            CREATE TABLE user_plans(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT,
                                    plan_id INTEGER, plan_name TEXT, order_no TEXT, billing_mode TEXT,
                                    price REAL, quota_bytes INTEGER, used_bytes INTEGER, usage_started_at INTEGER,
                                    status TEXT, max_ports INTEGER, traffic_limit_bytes INTEGER,
                                    bandwidth_limit_kbps INTEGER, duration_days INTEGER, node_id INTEGER,
                                    starts_at INTEGER, expires_at INTEGER, created_at INTEGER);
            CREATE TABLE user_plan_ports(id INTEGER PRIMARY KEY AUTOINCREMENT, user_plan_id INTEGER,
                                         user_id INTEGER, node_id INTEGER, port INTEGER,
                                         created_at INTEGER, release_at INTEGER DEFAULT 0);
            CREATE TABLE ports(node_id INTEGER, port INTEGER, user_id INTEGER);
            CREATE TABLE tunnels(id INTEGER PRIMARY KEY, node_id INTEGER, user_id INTEGER, name TEXT,
                                 proxy_type TEXT, local_port INTEGER, remote_port INTEGER);
            INSERT INTO users(id, username, role) VALUES(7, 'tester', 'user');
            INSERT INTO nodes VALUES(1, 1, '["tcp","udp"]', 0, 0);
            INSERT INTO plans VALUES(52, 'time', 1, 0, 2, 30, 0, 0, 0, 0);
            INSERT INTO ports VALUES(1, 22001, NULL), (1, 22002, NULL), (1, 22003, NULL), (1, 22004, NULL);
            """
        )
        self.user = self.conn.execute("SELECT * FROM users WHERE id=7").fetchone()

    def _order(self, order_no):
        self.conn.execute(
            "INSERT INTO orders(order_no,user_id,plan_id,plan_name,amount,max_ports,duration_days,"
            "traffic_limit_bytes,bandwidth_limit_kbps,node_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (order_no, 7, 52, "基础版", 0, 2, 30, 0, 0, 1),
        )
        return self.conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()

    def test_same_plan_twice_creates_two_plan_rows_and_disjoint_ports(self):
        o1 = self._order("T-1")
        ok, msg = fml.provision_order(self.conn, o1)
        self.assertTrue(ok, msg)
        self.conn.commit()

        ok, msg = fml.provision_order(self.conn, o1)
        self.assertTrue(ok, msg)
        self.conn.commit()

        plans = self.conn.execute("SELECT * FROM user_plans WHERE user_id=7 AND plan_id=52 ORDER BY id").fetchall()
        self.assertEqual(len(plans), 2)

        sets = []
        for p in plans:
            ports = [int(r["port"]) for r in self.conn.execute(
                "SELECT port FROM user_plan_ports WHERE user_plan_id=? ORDER BY port", (p["id"],)).fetchall()]
            self.assertEqual(len(ports), 2)
            sets.append(set(ports))
        self.assertEqual(len(sets[0] & sets[1]), 0)
        self.assertTrue(sets[0] & {22001, 22002, 22003, 22004})

        owned = [int(r["port"]) for r in self.conn.execute(
            "SELECT port FROM ports WHERE node_id=1 AND user_id=7 ORDER BY port").fetchall()]
        self.assertEqual(len(owned), 4)

    def test_each_plan_row_keeps_its_own_ports_on_expiry(self):
        o1 = self._order("T-2")
        ok, _ = fml.provision_order(self.conn, o1)
        self.assertTrue(ok)
        self.conn.commit()
        first = self.conn.execute("SELECT * FROM user_plans ORDER BY id LIMIT 1").fetchone()
        ok, _ = fml.provision_order(self.conn, o1)
        self.assertTrue(ok)
        self.conn.commit()
        second = self.conn.execute("SELECT * FROM user_plans ORDER BY id DESC LIMIT 1").fetchone()

        fml.release_plan_resources(self.conn, first, keep_ports=False)
        self.conn.commit()

        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM user_plan_ports WHERE user_plan_id=?", (first["id"],)).fetchone()[0], 0)
        second_ports = self.conn.execute(
            "SELECT port FROM user_plan_ports WHERE user_plan_id=?", (second["id"],)).fetchall()
        self.assertEqual(len(second_ports), 2)
        for row in second_ports:
            owner = self.conn.execute(
                "SELECT user_id FROM ports WHERE node_id=1 AND port=?", (int(row["port"]),)).fetchone()
            self.assertEqual(int(owner["user_id"]), 7)

    def teardown(self):
        self.conn.close()


if __name__ == "__main__":
    unittest.main()
