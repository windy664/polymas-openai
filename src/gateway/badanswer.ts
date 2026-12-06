// badanswer.ts —— Python is_bad_answer 家族（阶段 6 · 最小可起网关）
//
// ⚠️ 逐字照搬 polymas_openai.py 的 strip_html / is_empty_answer / is_error_object /
//    is_refusal / is_echo / is_degenerate / is_persona_takeover / is_bad_answer。
//    「坏答复 ⇒ 重试」是 ask / ask_stream 的核心控制流，改错会静默吞掉好答案或死循环重试。
//
// ⭐ 三处 Python 语义必须记住：
//   ① `len(t)` 是**码点**数（不是 UTF-16 长度）⇒ 用 pyLen
//   ② `json.loads` 用 pyLoads（Python 语义：认 NaN/Infinity；失败即 False）
//   ③ `re.fullmatch(r"[\s\W_]*", t)` 在 Python 是 **Unicode** 语义：
//      \w 含中文 ⇒ 中文**不**匹配 \W。JS 的 \W 是 ASCII 语义（中文会被算成 \W），
//      所以这里**不能**直接写 /^[\s\W_]*$/，改用 Unicode property：
//      「非 \w」= [^\p{L}\p{N}_]（\s ⊂ \W，_ ⊂ \w ⇒ [\s\W_] ≡ \W）
import { PyDict, pyLoads, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { pyLen } from "../prompt/pystr.ts";

const BR_RE = /<br\s*\/?>/g;
const CLOSE_RE = /<\/(p|div|li|tr)>/g;
const TAG_RE = /<[^>]+>/g;

/** Python strip_html：四个 re.sub（都是**全局**）按原顺序，再 strip() */
export function stripHtml(s: string): string {
  let t = s.replace(BR_RE, "\n").replace(CLOSE_RE, "\n").replace(TAG_RE, "");
  t = t.split("&nbsp;").join(" ");
  t = t.split("&amp;").join("&");
  t = t.split("&lt;").join("<");
  t = t.split("&gt;").join(">");
  return pyStrip(t);
}

export function isEmptyAnswer(a: string): boolean {
  return stripHtml(a).trim() === "";
}

export function isErrorObject(a: string): boolean {
  const lr = pyLoads(a);
  if (!lr.ok) return false;
  const o = lr.value;
  return o instanceof PyDict && o.has("error");
}

const REFUSAL_KEYS = [
  "我无法回答", "无法提供", "抱歉，我不能",
  "超出我的能力范围", "课程范围外", "我不太确定这个问题",
];

export function isRefusal(a: string): boolean {
  const t = stripHtml(a);
  for (const k of REFUSAL_KEYS) {
    if (t.includes(k)) return true;
  }
  return false;
}

export function isEcho(a: string, prompt: string): boolean {
  const t = stripHtml(a);
  const p = stripHtml(prompt);
  return pyLen(t) > 6 && pyLen(p) > 6 && t === p;
}

/** Python: re.fullmatch(r"[\s\W_]*", t) —— Unicode 语义（见文件头 ③） */
const NON_WORD_RE = /^(?:[^\p{L}\p{N}_])*$/u;
/** Python: re.search(r"[一-鿿A-Za-z0-9]", t) */
const MEANING_RE = /[\u4e00-\u9fffA-Za-z0-9]/;

export function isDegenerate(a: string): boolean {
  const t = stripHtml(a);
  if (!t) return true;
  return NON_WORD_RE.test(t) && !MEANING_RE.test(t);
}

const PERSONA = ["我是你的", "作为你的", "作为一位", "我是您的", "作为您的"];

export function isPersonaTakeover(a: string): boolean {
  const t = stripHtml(a);
  if (!t) return false;
  const hit = PERSONA.some((p) => t.includes(p));
  // 有产出（正文够长）就不算接管
  return hit && pyLen(t) < 120 && !t.includes("？") && !t.includes("?");
}

/** Python is_bad_answer：六个判据**或**起来（顺序照搬） */
export function isBadAnswer(answer: string, prompt: string): boolean {
  return isEmptyAnswer(answer)
    || isErrorObject(answer)
    || isRefusal(answer)
    || isEcho(answer, prompt)
    || isDegenerate(answer)
    || isPersonaTakeover(answer);
}

export const _badanswerUnused = null as unknown as PyVal;
