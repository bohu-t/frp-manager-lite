import sqlite3
import unittest
from unittest.mock import patch
from test_node_protocols import fml

class PreconfiguredOrderTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript('''CREATE TABLE nodes(id INTEGER, active INTEGER, protocols TEXT, vhost_http_port INTEGER, vhost_https_port INTEGER);
        CREATE TABLE tunnels(node_id INTEGER,user_id INTEGER,plan_id INTEGER,name TEXT,proxy_type TEXT,local_ip TEXT,local_port INTEGER,remote_port INTEGER,custom_domains TEXT,secret_key TEXT,created_at INTEGER);
        CREATE TABLE ports(node_id INTEGER,port INTEGER,user_id INTEGER);
        CREATE TABLE user_plans(user_id INTEGER,quota_bytes INTEGER,status TEXT,expires_at INTEGER,billing_mode TEXT);
        INSERT INTO nodes VALUES(1,1,'["tcp","udp","http","https","tcpmux","stcp","xtcp"]',80,443);
        INSERT INTO ports VALUES(1,22001,NULL);''')
        self.user = {'id': 7}
        self.plan = {'max_ports': 7, 'billing_mode':'time', 'traffic_limit_bytes':0}

    def item(self, proto, **kw):
        return {**dict(name=proto, proxy_type=proto, local_port=80), **kw}

    def test_all_protocols_and_no_port_domain(self):
        items = [self.item('tcp',remote_port=22001), self.item('udp'), self.item('http',custom_domains='a.example.com'), self.item('https',custom_domains='b.example.com'), self.item('tcpmux',custom_domains='c.example.com'),self.item('stcp'), self.item('xtcp')]
        parsed = fml.validate_preconfigured_tunnels(self.conn,self.user,1,items,self.plan)
        self.assertEqual([p['remote_port'] for p in parsed[2:]], [0]*5)
        self.assertTrue(parsed[-1]['secret_key'])
        with self.assertRaisesRegex(ValueError,'没有可用公网端口'):
            fml.create_preconfigured_tunnels(self.conn,self.user,1,parsed,7,[22001],1)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM tunnels').fetchone()[0],1)
        self.conn.rollback()

    def test_rejections(self):
        for item in (self.item('http'),self.item('tcp',remote_port=22222),self.item('ftp'),self.item('stcp',local_ip='x',local_port=0)):
            with self.subTest(item=item),self.assertRaises(ValueError):
                fml.validate_preconfigured_tunnels(self.conn,self.user,1,[item],self.plan)
        self.plan['billing_mode']='traffic'
        with self.assertRaisesRegex(ValueError,'流量额度'):
            fml.validate_preconfigured_tunnels(self.conn,self.user,1,[self.item('http',custom_domains='a.example.com')],self.plan)

    def tearDown(self):
        self.conn.close()
