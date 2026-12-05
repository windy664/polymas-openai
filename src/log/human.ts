// human.ts —— Python _human(rec)（polymas_log.py 第 89~144 行）
//
// ⚠️ 这是**给人看的一行**，判据逐字对齐（含单位 / 顺序 / 分隔符 ` │ ` / 空值显示）。
// ⚠️ 非 request 事件：字段顺序 = rec 的插入序；跳过 ts / event；跳过 None 与 ""。
// ⚠️ `%.1f` / `_scale` / `int(x or 0)` 全部走 format.ts（精确舍入）。
import { PyDict, PyNum, type PyVal } from "../protocol/pyjson.ts";
import { pySlice, pyStr, pyTruthy } from "../prompt/pystr.ts";
import {
  pyAsFloat,
  pyFixed1,
  pyIntOrZero,
  pyScale,
  pyStrftimeHms,
} from "./format.ts";
import { reasoningCap } from "./cap.ts";

const ZERO = new PyNum("0");

/** Python `x or dflt` */
function pyOr(v: PyVal | undefined, dflt: PyVal): PyVal {
  return pyTruthy(v) ? (v as PyVal) : dflt;
}

/** Python _human(rec) */
export function human(
  rec: PyDict,
  now: number,
  capFn: () => bigint = reasoningCap,
): string {
  const ev = rec.get("event");
  if (ev !== "request") {
    const parts: string[] = [];
    // ⚠️ rec.get("event", "ev")：键**缺失**才是 "ev"；键存在但值是 None ⇒ "None"
    parts.push("[polymas-" + (rec.has("event") ? pyStr(ev) : "ev") + "]");
    parts.push(pyStrftimeHms(now));
    for (const k of rec.keys) {
      if (k === "ts" || k === "event") continue;
      const v = rec.get(k);
      // ⚠️ Python: if v is None or v == ""  ⇒ 0 / False / [] 都不等于 ""，会被打印
      if (v === null || v === "") continue;
      parts.push(k + "=" + pyStr(v));
    }
    return parts.join(" ");
  }

  const ok = pyIntOrZero(rec.get("ok"));
  const mark = ok !== 0n ? "OK " : "FAIL";
  const model = pyStr(pyOr(rec.get("model"), "-"));
  const up = pyStr(pyOr(rec.get("upstream"), "-"));
  const pair = model === up ? model : model + "→" + up;
  const total = Number(pyIntOrZero(rec.get("ms"))) / 1000;

  const sec = (key: string): string => {
    const v = rec.get(key);
    if (v === null) return "-";
    // ⚠️ Python: (v or 0) / 1000.0 ⇒ v 是真值字符串时抛 TypeError
    return pyFixed1(pyAsFloat(pyOr(v, ZERO)) / 1000);
  };

  const segs: string[] = [];
  segs.push("[polymas-req] " + pyStrftimeHms(now) + " " + mark + " " + pair);
  segs.push(pyFixed1(total) + "s");
  segs.push("首字" + sec("first_r_ms") + " 思考" + sec("think_ms"));
  segs.push(pyScale(pyOr(rec.get("prompt_chars"), ZERO)) + "字");
  // ⚠️ %s of None ⇒ "None"（不是 "-"）
  segs.push("in=" + pyStr(rec.get("tokens_in")) + " out=" + pyStr(rec.get("tokens_out")));
  segs.push("思考=" + pyScale(pyOr(rec.get("reasoning_chars"), ZERO)) + "字");

  const cap = capFn();
  const rc = pyIntOrZero(rec.get("reasoning_chars"));
  if (cap !== 0n && rc > cap) {
    segs.push("✂思考封顶(客户端只收到前" + pyScale(new PyNum(cap.toString())) + "字)");
  }

  const tail: string[] = [];
  for (const k of [
    "status", "tool_calls", "auto", "ct", "agent", "stream",
    "proto_broken", "truncated", "loose_json", "finish",
  ]) {
    const v = rec.get(k);
    if (v === null || v === "") continue;
    tail.push(k + "=" + pyStr(v));
  }

  let line = segs.join(" │ ");
  if (tail.length > 0) line += " │ " + tail.join(" ");
  if (pyTruthy(rec.get("error"))) {
    // ⚠️ str(...)[:120] 是**码点**切片
    line += " │ ⚠ " + pySlice(pyStr(rec.get("error")), 0, 120);
  }
  return line;
}

