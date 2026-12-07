// tools/ts_response_dump_probe.mjs —— 出站响应体转储探针
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法。期望值全在 tools/test_response_dump.py 里硬编码。
import { mkdtempSync, readFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { dumpEnabled, dumpResponse, decodeStrict } from "../src/log/dump.ts";

const dir = mkdtempSync(join(tmpdir(), "polymas-dump-"));
const out = {};

function readAll(p) {
  if (!existsSync(p)) return null;
  return readFileSync(p, "utf8");
}

// ① 缺省关：一行都不许写
const offEnv = { POLYMAS_DUMP_FILE: join(dir, "off.jsonl") };
const offWrote = dumpResponse({ model: null, course: null, stream: 0, status: 200, contentType: null },
  Buffer.from("{\"a\":1}"), { env: offEnv, now: 1796630000 });
out.off = { enabled: dumpEnabled(offEnv), wrote: offWrote, file: readAll(offEnv.POLYMAS_DUMP_FILE) };

// ② 开：写一行，字段齐全
const p1 = join(dir, "r1.jsonl");
const env1 = { POLYMAS_DUMP_RESPONSE: "on", POLYMAS_DUMP_FILE: p1 };
const body1 = Buffer.from(JSON.stringify({ content: "测试答复" }), "utf8");
const ok1 = dumpResponse({ model: "deepseek-v4.1-flash", course: "c1", stream: 0, status: 200, contentType: "application/json" },
  body1, { env: env1, now: 1796630000.1234 });
const raw1 = readAll(p1);
out.on = {
  enabled: dumpEnabled(env1),
  wrote: ok1,
  lines: raw1 === null ? 0 : raw1.trimEnd().split("\n").length,
  rec: raw1 === null ? null : JSON.parse(raw1.trimEnd().split("\n")[0]),
};

// ③ 非法 UTF-8 ⇒ utf8_valid=0 且 fffd > 0
const p2 = join(dir, "r2.jsonl");
const env2 = { POLYMAS_DUMP_RESPONSE: "1", POLYMAS_DUMP_FILE: p2 };
const bad = Buffer.concat([Buffer.from("{\"c\":\""), Buffer.from([0xe4, 0xb8]), Buffer.from("\"}")]);
dumpResponse({ model: null, course: null, stream: 1, status: 200, contentType: "text/event-stream" },
  bad, { env: env2, now: 1796630001 });
const raw2 = readAll(p2);
out.bad = { rec: raw2 === null ? null : JSON.parse(raw2.trimEnd().split("\n")[0]) };

// ④ 超长 ⇒ truncated=1，stored_chars 受 MAX_BYTES 限制
const p3 = join(dir, "r3.jsonl");
const env3 = { POLYMAS_DUMP_RESPONSE: "on", POLYMAS_DUMP_FILE: p3, POLYMAS_DUMP_MAX_BYTES: "16" };
dumpResponse({ model: null, course: null, stream: 0, status: 200, contentType: null },
  Buffer.from("A".repeat(100)), { env: env3, now: 1796630002 });
const raw3 = readAll(p3);
out.big = { rec: raw3 === null ? null : JSON.parse(raw3.trimEnd().split("\n")[0]) };

// ⑤ 写不进去 ⇒ 返回 false 且**必须喊话**（纪律③）
const said = [];
const ok4 = dumpResponse({ model: null, course: null, stream: 0, status: 200, contentType: null },
  Buffer.from("x"), { env: { POLYMAS_DUMP_RESPONSE: "on", POLYMAS_DUMP_FILE: "/proc/polymas-nope/r4.jsonl" },
    now: 1796630003, sink: (l) => said.push(l) });
out.fail = { wrote: ok4, said: said };

// ⑥ 严格解码：合法 / 非法
out.dec = { good: decodeStrict(Buffer.from("中文", "utf8")), bad: decodeStrict(Buffer.from([0xe4, 0xb8])) };

console.log(JSON.stringify(out));
