// cli.ts —— 对拍入口（tools/diff_ts_py.py 调它）
//   node src/cli.ts --batch corpus/index.json   ⇒ stdout 一个 JSON：{id: {kind, calls|text, diag}}
//   node src/cli.ts --parse <file>              ⇒ 单条（调试用）
import { readFileSync, writeSync } from "node:fs";
import { dirname, join } from "node:path";
import { parseAgentReplySafe } from "./protocol/index.ts";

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
  process.stderr.write("用法: node src/cli.ts --batch <index.json> | --parse <file>\n");
  return 2;
}

process.exitCode = main(process.argv.slice(2));
