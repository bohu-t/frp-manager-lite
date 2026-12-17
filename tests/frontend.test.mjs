// 前端协议选项单测：从 frontend/app.js 提取真实函数源码在 vm 中执行。
import { readFileSync } from "node:fs";
import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";

const src = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");

function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`missing function: ${name}`);
  const open = src.indexOf("{", start);
  let depth = 0;
  let end = -1;
  for (let i = open; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) { end = i; break; }
    }
  }
  if (end < 0) throw new Error(`unbalanced function: ${name}`);
  return src.slice(start, end + 1);
}

const ctx = { NODE_PROTOCOLS: ["tcp", "udp", "http", "https", "stcp", "xtcp", "tcpmux"] };
vm.createContext(ctx);
vm.runInContext(
  [extractFn("computeNodeProtocolOptions"), extractFn("mergeCurrentProtocol"), extractFn("protoListText")].join("\n") + "\n",
  ctx,
);
const { computeNodeProtocolOptions, mergeCurrentProtocol, protoListText } = ctx;
// vm 里的数组跨 realm，deepEqual 之前先拷贝成普通数组
const scoped = (nodeId, map, fallback) => Array.from(computeNodeProtocolOptions(nodeId, map, fallback));
const merged = (types, current) => Array.from(mergeCurrentProtocol(types, current));

test("node-scoped protocols win over fallback", () => {
  const map = { "3": ["tcp", "udp"] };
  assert.deepEqual(scoped(3, map, ["tcp", "udp", "http"]), ["tcp", "udp"]);
});

test("string node id keys work", () => {
  const map = { "12": ["https"] };
  assert.deepEqual(scoped("12", map, null), ["https"]);
  // 数字与字符串键等价：后端 JSON 键是字符串
  assert.deepEqual(scoped(12, map, null), ["https"]);
});

test("falls back to panel default when node missing", () => {
  const map = {};
  assert.deepEqual(scoped(5, map, ["tcp"]), ["tcp"]);
});

test("falls back to full list when nothing provided", () => {
  assert.deepEqual(scoped(null, {}, null), ["tcp", "udp", "http", "https", "stcp", "xtcp", "tcpmux"]);
});

test("mergeCurrentProtocol keeps current type visible when editing", () => {
  assert.deepEqual(merged(["tcp", "udp"], "http"), ["tcp", "udp", "http"]);
  assert.deepEqual(merged(["tcp"], "tcp"), ["tcp"]);
  assert.deepEqual(merged(["tcp"], ""), ["tcp"]);
});

test("shipped code actually wires the helpers", () => {
  assert.ok(src.includes("computeNodeProtocolOptions(formNodeId"), "tunnel form must use node-scoped options");
  assert.ok(src.includes("mergeCurrentProtocol(allowedProxyTypes"), "edit mode must keep current protocol");
  assert.ok(src.includes('input[name="proto"]:checked'), "node edit form must collect checked protocols");
  assert.ok(src.includes("node_protocols") && src.includes("nodeProtocolsMap"), "dashboard payload map must be consumed");
  assert.ok(src.includes("protoListText(n.protocols, n.vhost_pending)"), "node list must render pending protocols");
  assert.ok(src.includes("__editNodePending"), "node edit form must surface pending state");
});

test("protoListText marks pending protocols distinctly", () => {
  assert.equal(protoListText(["tcp", "udp"], ["http", "https"]), "tcp/udp，http/https待就绪");
  assert.equal(protoListText(["tcp"], ["http"]), "tcp，http待就绪");
  assert.equal(protoListText(["tcp", "http"], ["http"]), "tcp/http");
  assert.equal(protoListText(["tcp", "http"], ["https"]), "tcp/http，https待就绪");
  assert.equal(protoListText(null, ["http"]), "tcp/udp，http待就绪");
  assert.equal(protoListText(["tcp"], null), "tcp");
  assert.equal(protoListText(undefined, undefined), "tcp/udp");
});

test('new instance order carries protocol-specific fields and hides unrelated port', () => {
  const source = readFileSync(new URL('../frontend/app.js', import.meta.url), 'utf8');
  assert.match(source, /custom_domains:String\(t\.custom_domains \|\| ''\)/);
  assert.match(source, /secret_key:String\(t\.secret_key \|\| ''\)/);
  assert.match(source, /const domain = \["http","https","tcpmux"\]/);
  assert.match(source, /!domain && !secret \? `<label class="nn-field"><span>公网端口/);
});
