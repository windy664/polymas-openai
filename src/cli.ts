// cli.ts —— 对拍入口（tools/diff_ts_py.py 调它）
//   node src/cli.ts --batch corpus/index.json   ⇒ stdout 一个 JSON：{id: {kind, calls|text, diag}}
//   node src/cli.ts --parse <file>              ⇒ 单条（调试用）
import { readFileSync, writeSync } from "node:fs";
import { dirname, join } from "node:path";
import { parseAgentReplySafe } from "./protocol/index.ts";
import { pyLoads, type PyVal, PyDict } from "./protocol/pyjson.ts";
import { buildAgentQuestion, buildPlainQuestion, formatEnvFacts, pickQuest, pyStr } from "./prompt/index.ts";

/** Python dict[str, str] ⇒ Map（保住插入序；非字符串值按 Python str() 落成字符串） */
function pyDictToStrMap(d: PyDict): Map<string, string> {
  const m = new Map<string, string>();
  for (const k of d.keys) {
    const v = d.map.get(k) as PyVal;
    m.set(k, typeof v === "string" ? v : pyStr(v));
  }
  return m;
}

/** Python io.open(..., encoding="utf-8") 默认 newline=None ⇒ 通用换行（\r\n / \r → \n） */
function readText(path: string): string {
  const raw = readFileSync(path, "utf8");
  return raw.split("\r\n").join("\n").split("\r").join("\n");
}

function writeOut(s: string): void {
  const buf = Buffer.from(s, "utf8");
  let off = 0;
  while (off < buf.length) off += writeSync(1, buf, off, buf.length - off);
}

function runOne(text: string, allowed: string[]): Record<string, unknown> {
  const diag: Record<string, unknown> = {};
  const [kind, val] = parseAgentReplySafe(text, allowed, diag);
  const rec: Record<string, unknown> = { kind, diag };
  if (kind === "calls") {
    rec["calls"] = (val as [string, string][]).map(([n, a]) => [n, a]);
  } else {
    rec["text"] = val;
  }
  return rec;
}

function main(argv: string[]): number {
  const mode = argv[0];
  if (mode === "--batch") {
    const idxPath = argv[1];
    if (!idxPath) {
      process.stderr.write("用法: node src/cli.ts --batch corpus/index.json\n");
      return 2;
    }
    const base = dirname(idxPath);
    // index.json 是我们自己写的合法 JSON（不是上游协议）⇒ 这里可以用 JSON.parse
    const idx = JSON.parse(readFileSync(idxPath, "utf8")) as {
      allowed: string[];
      items: { id: string; file?: string | null }[];
    };
    const out: Record<string, unknown> = {};
    for (const it of idx.items) {
      if (!it.file) continue;
      const text = readText(join(base, it.file));
      out[it.id] = runOne(text, idx.allowed);
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--prompt-batch") {
    const idxPath = argv[1];
    if (!idxPath) {
      process.stderr.write("用法: node src/cli.ts --prompt-batch corpus/prompts/index.json\n");
      return 2;
    }
    const base = dirname(idxPath);
    // index.json 是我们自己写的合法 JSON（不是上游协议）⇒ 这里可以用 JSON.parse
    const idx = JSON.parse(readFileSync(idxPath, "utf8")) as {
      items: { id: string; file?: string | null }[];
    };
    const out: Record<string, unknown> = {};
    for (const it of idx.items) {
      if (!it.file) continue;
      // ⚠️ 记录里的 messages / tools **必须走 pyLoads**：JSON.parse 会把
      //    「整数样式键」提前 ⇒ schema 属性名顺序与 Python dict 插入序不一致
      const raw = readText(join(base, it.file));
      const lr = pyLoads(raw);
      if (!lr.ok || !(lr.value instanceof PyDict)) {
        process.stderr.write("无法解析语料: " + it.file + "\n");
        return 2;
      }
      const rec = lr.value;
      const messages = rec.get("messages");
      const tools = rec.get("tools");
      const compactV = rec.get("compact_lite");
      const fsV = rec.get("forward_system");
      const compact = compactV === true;
      const fs = fsV === true;
      const quest = pickQuest(messages as PyVal, "")[1];
      const text = compact
        ? buildPlainQuestion(messages as PyVal, quest, fs)
        : buildAgentQuestion(messages as PyVal, tools as PyVal, quest, fs, "");
      out[it.id] = { text };
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--env-facts") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --env-facts <cases.json>\n");
      return 2;
    }
    // ⚠️ 键序必须保住 ⇒ 走 pyLoads，不能用 JSON.parse
    const lr = pyLoads(readText(f));
    if (!lr.ok || !(lr.value instanceof PyDict)) {
      process.stderr.write("无法解析: " + f + "\n");
      return 2;
    }
    const cases = lr.value.get("cases");
    const out: Record<string, unknown> = {};
    if (Array.isArray(cases)) {
      for (const c of cases) {
        if (!(c instanceof PyDict)) continue;
        const idV = c.get("id");
        const id = typeof idV === "string" ? idV : String(idV);
        const factsV = c.get("facts");
        const extraV = c.get("extra");
        const facts = factsV instanceof PyDict ? pyDictToStrMap(factsV) : new Map<string, string>();
        const extra = typeof extraV === "string" ? extraV : "";
        out[id] = { text: formatEnvFacts(facts, extra) };
      }
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--parse") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --parse <file>\n");
      return 2;
    }
    const allowed = [
      "edit", "glob", "grep", "question", "read", "shell", "skill",
      "subagent", "todowrite", "webfetch", "websearch", "write", "execute",
    ];
    writeOut(JSON.stringify(runOne(readText(f), allowed)) + "\n");
    return 0;
  }
  process.stderr.write("用法: node src/cli.ts --batch <index.json> | --parse <file> | --prompt-batch <index.json>\n");
  return 2;
}

process.exitCode = main(process.argv.slice(2));
