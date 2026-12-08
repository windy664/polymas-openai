// switches.ts —— 提示词装配层的 env 开关与常量
//
// ⚠️⚠️ 两条纪律：
//  ① **每次调用读 env**（Python 侧那几个模块级常量是 import 期读的；本层按方案要求
//     做成函数 ⇒ 只要进程内 env 不变，行为与 Python 逐字一致）。
//  ② **缺省值逐个对齐**，而且**每个开关的判定口径不一样**（Python 侧就不是统一写法）：
//     · 多数是 `(os.environ.get(X) or "").strip().lower() in ("1","on","true","yes")`
//     · `_desc_compress_on` **没有 .lower()**（"ON" 不算开！）
//     · `_tool_need_hint_on` / `_tool_scaffold_on` 是**反向**判定（缺省开）
//     · `extra_prompt` 只 .strip()
import { pyLower } from "../protocol/pyjson.ts";
import { pyStrip, pyIntStrict, pyFloatStrict } from "./pystr.ts";

export const MAX_TOOLS = 24;
// ⚠️ 2026-12-06 用户要求「尊重原生消息」：上一步工具返回**缺省原样**（不再硬砍 2000 字），
//    要截断用 POLYMAS_TOOL_RESULT_CHARS，且截断必带「已截断」标记。
export const UNWRAP_DEPTH = 3;
export const MAX_ENUM_VALUES = 8;
export const MAX_ENUM_VALUE_CHARS = 40;
export const DEFAULT_DESC_BUDGET = 4600;

export const PROTOCOL_REQUIREMENT =
  "要求：直接输出 JSON 本身，不要解释、不要加代码块、不要反问、" +
  "不要教学引导、不要 emoji。";

export const PROTOCOL_REQUIREMENT_PLAN =
  "要求：直接输出 JSON 本身，不要解释、不要加代码块、" +
  "不要教学引导、不要 emoji。";

function rawEnv(name: string): string {
  return process.env[name] ?? "";
}

/** Python: (os.environ.get(X) or "").strip().lower() in ("1","on","true","yes") */
function envTruthy(name: string): boolean {
  const v = pyLower(pyStrip(rawEnv(name)));
  return v === "1" || v === "on" || v === "true" || v === "yes";
}

/** Python: os.environ.get(X, D).strip().lower() not in ("0","off","false","no") */
function envNotFalsy(name: string, dflt: string): boolean {
  const v = pyLower(pyStrip(rawEnv(name) || dflt));
  return !(v === "0" || v === "off" || v === "false" || v === "no");
}

// ── 数值常量（Python 是 import 期 int()/float()，非法值直接抛）──────────────

export function maxContextChars(): number {
  const v = rawEnv("POLYMAS_MAX_CONTEXT_CHARS");
  return v ? pyIntStrict(v) : 200000;
}

export function contextHeadRatio(): number {
  const v = rawEnv("POLYMAS_CONTEXT_HEAD_RATIO");
  return v ? pyFloatStrict(v) : 0.4;
}

export function maxDescChars(): number {
  const v = rawEnv("POLYMAS_MAX_DESC_CHARS");
  return v ? pyIntStrict(v) : 80;
}

export function maxParamsChars(): number {
  const v = rawEnv("POLYMAS_MAX_PARAMS_CHARS");
  return v ? pyIntStrict(v) : 400;
}

/** Python: try int(env or DEFAULT) except ValueError: DEFAULT; max(200, v) */
export function descBudget(): number {
  let v = DEFAULT_DESC_BUDGET;
  const raw = rawEnv("POLYMAS_DESC_BUDGET");
  if (raw) {
    try {
      v = pyIntStrict(raw);
    } catch (e) {
      v = DEFAULT_DESC_BUDGET;
    }
  }
  return Math.max(200, v);
}

// ── 开关 ────────────────────────────────────────────────────────────────

/**
 * ⭐ 历史里**每条工具结果**的截断字数（码点）；0 = 不截断（缺省 ⇒ 与 Python 逐字一致）。
 * 2026-12-06 核到：只有 build.ts 的 toolTail 那一条被截到 MAX_TOOL_RESULT_CHARS，
 * 历史里的 role=tool 消息是**全量渲染**的（实测单条 1~7 千字，一轮 8 条）。
 */
export function histToolChars(): number {
  const v = rawEnv("POLYMAS_HIST_TOOL_CHARS");
  return v ? pyIntStrict(v) : 0;
}

/**
 * ⭐ 历史里 assistant 的 **tool_calls 参数**保留字数；0 = 原样（缺省）。
 * 2026-12-06 用户要求「尊重原生消息」：原来**无条件**砍到 200 字且不带标记
 * ⇒ 生产实测 27 条摘要里 22 条是半截 JSON（模型看不到自己上一步 edit 的完整参数）。
 */
export function histCallArgsChars(): number {
  const v = rawEnv("POLYMAS_HIST_CALL_ARGS_CHARS");
  return v ? pyIntStrict(v) : 0;
}

/**
 * ⭐ 上一步工具返回（toolTail）保留字数；0 = 原样（缺省）。
 * 原来硬编码 2000 且**静默**截断（纪律③：静默失败不许静默），砍掉的正是最新鲜的上下文。
 */
export function toolResultChars(): number {
  const v = rawEnv("POLYMAS_TOOL_RESULT_CHARS");
  return v ? pyIntStrict(v) : 0;
}

export function toolFenceOn(): boolean {
  return envTruthy("POLYMAS_TOOL_FENCE");
}

export function plainFinalOn(): boolean {
  return envTruthy("POLYMAS_PLAIN_FINAL");
}

export function planAskHintOn(): boolean {
  return envTruthy("POLYMAS_PLAN_ASK_HINT");
}

export function questRealUserOn(): boolean {
  return envTruthy("POLYMAS_QUEST_REAL_USER");
}

export function softProtocolOn(): boolean {
  // ⚠️ Python: os.environ.get(SOFT_PROTOCOL_ENV, "0") ⇒ 缺省 "0"
  const v = pyLower(pyStrip(rawEnv("POLYMAS_AGENT_SOFT_PROTOCOL") || "0"));
  return v === "1" || v === "on" || v === "true" || v === "yes";
}

export function toolNeedHintOn(): boolean {
  return envNotFalsy("POLYMAS_AGENT_TOOL_HINT", "1");
}

export function toolScaffoldOn(): boolean {
  return envNotFalsy("POLYMAS_TOOL_SCAFFOLD", "1");
}

/** ⚠️ Python 这里**没有 .lower()**：`(env or "").strip() in ("1","true","yes","on")` */
/**
 * 工具参数 schema 是否**原样**进 prompt（不做 compactParams 的「只留类型|描述」压缩）。
 * ⭐ 2026-12-08 用户要求：压缩严重干扰上游注意力。
 *   缺省**跟随** POLYMAS_DESC_COMPRESS 的反面（压缩关 ⇒ schema 也原样）⇒ 改一个开关就一致。
 *   显式 POLYMAS_TOOL_SCHEMA_RAW=0/1 可单独覆盖。
 */
export function toolSchemaRawOn(): boolean {
  const v = rawEnv("POLYMAS_TOOL_SCHEMA_RAW");
  if (v !== undefined && v !== "") return envTruthy("POLYMAS_TOOL_SCHEMA_RAW");
  return !descCompressOn();
}

export function descCompressOn(): boolean {
  const v = pyStrip(rawEnv("POLYMAS_DESC_COMPRESS"));
  return v === "1" || v === "true" || v === "yes" || v === "on";
}

/**
 * 教学示例用**假工具**（arXiv:2407.04997 / openclaw-zero-token）：
 * 拿真实工具名举例，模型会把示例当成「真能调的工具」而混淆。
 * ⚠️ 缺省关 ⇒ TS 与 Python 逐字一致（diff_prompt_ts_py.py 不会红）。
 */
export function toolExampleFakeOn(): boolean {
  return envTruthy("POLYMAS_TOOL_EXAMPLE_FAKE");
}

/**
 * ⭐⭐ 压缩后**保底补回「触发条件」**（2026-12-06 full 冒烟 O5/O6/O7 抓到的根因）：
 *   question 596→71 字、todowrite 512→54 字，压完只剩一句 lead，
 *   「什么时候该用」整句被砍（"Use it proactively when a task has 3 or more distinct steps"、
 *   "Clarify ambiguous instructions"）⇒ 模型不会选它们。
 *   openclaw 敢把描述压到 3 个词，是因为它的 6 个工具语义自明；我们的不是。
 * ⚠️ 缺省关 ⇒ TS 与 Python 逐字一致（diff_prompt_ts_py.py 不红）。
 */
export function descKeepTriggerOn(): boolean {
  return envTruthy("POLYMAS_DESC_KEEP_TRIGGER");
}

/** ⭐ ```tool_json 围栏协议（openclaw-zero-token 风格）；缺省关 */
export function protoFenceOn(): boolean {
  return envTruthy("POLYMAS_TOOL_PROTO_FENCE");
}

export function toolOrderHead(): boolean {
  return pyLower(pyStrip(rawEnv("POLYMAS_TOOL_ORDER"))) === "head";
}

export function toolBlockAtHead(): boolean {
  return pyLower(pyStrip(rawEnv("POLYMAS_TOOL_BLOCK_AT"))) === "head";
}

export function toolWordingPlain(): boolean {
  return pyLower(pyStrip(rawEnv("POLYMAS_TOOL_WORDING"))) === "plain";
}

/** Python: os.environ.get(EXTRA_PROMPT_ENV, "").strip() */
export function extraPrompt(): string {
  return pyStrip(rawEnv("POLYMAS_AGENT_EXTRA_PROMPT"));
}

// ── Kimi 原生历史（2026-12-07 用户要求）──────────────────────────────────

export type KimiHistMode = "off" | "on" | "ab";

/**
 * POLYMAS_KIMI_NATIVE_HISTORY：off（缺省）/ on / ab（逐请求交替，先 a=原生）。
 * ⚠️ 缺省 **off** ⇒ 生产行为逐字不变；ab 用来在生产做 A/B（臂记进请求日志 kimi_hist）。
 */
export function kimiNativeHistoryModeOf(env: Record<string, string | undefined>): KimiHistMode {
  const raw = env["POLYMAS_KIMI_NATIVE_HISTORY"];
  const v = pyLower(pyStrip(raw === undefined || raw === null ? "" : String(raw)));
  if (v === "on" || v === "1" || v === "true" || v === "yes") return "on";
  if (v === "ab") return "ab";
  return "off";
}

export function kimiNativeHistoryMode(): KimiHistMode {
  return kimiNativeHistoryModeOf(process.env as Record<string, string | undefined>);
}

let abFlip = 0;

/** 本次请求走哪条臂：off / on / a（原生历史）/ b（legacy） */
export function kimiNativeHistoryArm(
  env: Record<string, string | undefined>,
): "off" | "on" | "a" | "b" {
  const m = kimiNativeHistoryModeOf(env);
  if (m === "on") return "on";
  if (m === "off") return "off";
  abFlip = (abFlip + 1) % 2;
  return abFlip === 1 ? "a" : "b";
}

// ── Kimi 输出侧原生 XTML 教学（2026-12-07）──────────────────────────────
//
// ⭐ 用户判断（正确）：**教原生、收的时候归一**。解析端已容忍三种已知写残
//    （"<" 可省、竖线 1~2 根、属性收尾引号可缺，见 native.ts 的 XTML_MARK_RE /
//    XTML_SEP_RE / ATTR_LENIENT_RE），另有拒派重发 + 唯一匹配反推兜底
//    ⇒ 写残不等于丢调用。output 教学若退回 <tool>，就会跟「历史用 XTML 示范」
//    自相矛盾（示范一套、要求另一套）。
//
// ⚠️ 缺省 **off**：生产行为逐字不变；置 on 时 kimi 的骨架变成官方 XTML。
export function kimiXtmlTeachOn(
  env: Record<string, string | undefined> = process.env as Record<string, string | undefined>,
): boolean {
  const raw = env["POLYMAS_KIMI_XTML_TEACH"];
  const v = pyLower(pyStrip(raw === undefined || raw === null ? "" : String(raw)));
  return v === "on" || v === "1" || v === "true" || v === "yes";
}

// ── 「答复不可用 ⇒ 上游重发一次」（2026-12-07 用户拍板）──────────────────

export type BrokenRetryMode = "off" | "on" | "ab";

/**
 * POLYMAS_BROKEN_RETRY：off（缺省）/ on / ab（逐请求交替，先 a=开）。
 * ⚠️ 缺省 **off** ⇒ 生产行为逐字不变；ab 用来在生产做 A/B（臂记进请求日志 retry_arm）。
 */
export function brokenRetryModeOf(env: Record<string, string | undefined>): BrokenRetryMode {
  const raw = env["POLYMAS_BROKEN_RETRY"];
  const v = pyLower(pyStrip(raw === undefined || raw === null ? "" : String(raw)));
  if (v === "on" || v === "1" || v === "true" || v === "yes") return "on";
  if (v === "ab") return "ab";
  return "off";
}

export function brokenRetryMode(): BrokenRetryMode {
  return brokenRetryModeOf(process.env as Record<string, string | undefined>);
}

let retryFlip = 0;

/** 本次请求走哪条臂：off / on / a（开）/ b（关） */
export function brokenRetryArm(
  env: Record<string, string | undefined>,
): "off" | "on" | "a" | "b" {
  const m = brokenRetryModeOf(env);
  if (m === "on") return "on";
  if (m === "off") return "off";
  retryFlip = (retryFlip + 1) % 2;
  return retryFlip === 1 ? "a" : "b";
}

// ── 协议自我修复（2026-12-07 用户要求）──────────────────────────────────

export type ProtoRepairMode = "off" | "on" | "ab";

/**
 * POLYMAS_PROTO_REPAIR：off（缺省）/ on / ab（逐请求交替，先 a=开）。
 * ⚠️ 缺省 **off**：A 类（官方 token 全角还原）**不受开关影响、总是做**；
 *    这个开关只管 B 类「补收尾」（会把原来拒派的块变成派发 ⇒ 必须能 A/B）。
 */
export function protoRepairModeOf(env: Record<string, string | undefined>): ProtoRepairMode {
  const raw = env["POLYMAS_PROTO_REPAIR"];
  const v = pyLower(pyStrip(raw === undefined || raw === null ? "" : String(raw)));
  if (v === "on" || v === "1" || v === "true" || v === "yes") return "on";
  if (v === "ab") return "ab";
  return "off";
}

let repairFlip2 = 0;

/** 本次请求走哪条臂：off / on / a（开）/ b（关） */
export function protoRepairArm(
  env: Record<string, string | undefined>,
): "off" | "on" | "a" | "b" {
  const m = protoRepairModeOf(env);
  if (m === "on") return "on";
  if (m === "off") return "off";
  repairFlip2 = (repairFlip2 + 1) % 2;
  return repairFlip2 === 1 ? "a" : "b";
}

/**
 * 第一轮耗时超过它就不重发（毫秒）；0 = 不限。
 * ⚠️ 缺省 300000（5 分钟）：kimi 长上下文单条 170~370s，再翻倍 opencode 会自己断开（499）。
 */
export function retryMaxFirstMs(env: Record<string, string | undefined>): number {
  const raw = env["POLYMAS_RETRY_MAX_FIRST_MS"];
  const s = raw === undefined || raw === null ? "" : String(raw).trim();
  if (!s) return 300000;
  try {
    return pyIntStrict(s);
  } catch {
    return 300000;
  }
}
