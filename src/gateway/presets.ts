// presets.ts —— 客户端预设 + 模型能力表（**查表，不在请求路径上现场算**）
//
// 背景（2026-12-08 实测）：上游 /polymas/models 只给 modelCode / modelName /
//   reasoningEffort / kind / visible / multimodal / modelDefault 这类**展示字段**，
//   **一个上下文字段都没有**。⇒ 客户端只能拿兜底值（opencode 那份 opencode.json 里
//   22 个模型全写 limit.context=80000），而生产真实请求到了 tokens_in=129363，
//   是配置值的 1.6 倍 ⇒ 压缩触发阈值失真、压缩请求自身超窗、被截断成 50113。
//
// 本模块做两件事：
//   ① CLIENT_PRESETS：两类客户端预设（opencode / anthropic-sdk）。命中即取预设，
//      预设决定「模型清单长什么样、能力如何声明」，**不在每次请求上重算**。
//   ② MODEL_INFO：每个上游模型一条能力记录（窗口 / 输入 / 输出 / 工具 / 多模态），
//      由 enrichModelDict() 补进 /v1/models 与 /polymas/models 的响应。
//
// ⚠️ 窗口值是**网关侧保守值**，不是上游声明值——上游根本没有这个字段。
//    等上游给出真实窗口后**只改这张表**，客户端不用动。
//    保守方向是「宁可早压缩，不可超窗」：超窗会截断整轮，早压缩只是多一次摘要。
//
// ⭐⭐ 2026-12-13 生产实证（这是**唯一正确**的调窗口位置）：
//    客户端会把这个 `input` 直接当成自己的上下文窗口用 —— mcode 的 config.yaml 里
//    60 个 polymas 模型的 limit.context 全被回填成这里的 110000，于是历史一直胀到
//    **347k 字符 / 86.7k token** 才考虑压缩（实测入站报文 430KB、89 条消息）。
//    ⛔ 所以「把窗口调保守」必须调**这里**，改客户端配置只会被下一次拉模型清单覆盖回去。
//    ⛔ DS 官方 1,048,576 token 是**模型上限**，不是该广告给客户端的值：
//       给满客户端就一直不压缩 ⇒ 单轮报文无限膨胀。
//    ⇒ 现在按 64K 广告：留出 output(8192) 余量后 input = 56000。
import { PyDict, PyNum, type PyVal } from "../protocol/pyjson.ts";

// ── ② 模型能力表 ────────────────────────────────────────────────────

export interface ModelInfo {
  /** 上下文总窗口（token） */
  context: number;
  /** 输入上限：留出输出余量后的值（context - output 再打点折） */
  input: number;
  /** 输出上限（max_tokens 的建议值） */
  output: number;
  /** 是否支持工具调用 */
  tools: boolean;
  /** 是否支持多模态输入 */
  multimodal: boolean;
}

/** 保守兜底：模型不在表里时用它（绝不给出「无上限」这种值） */
export const DEFAULT_MODEL_INFO: ModelInfo = {
  context: 64000,
  input: 56000,
  output: 8192,
  tools: true,
  multimodal: false,
};

/**
 * 逐模型能力表。键一律小写（查表前先 toLowerCase）。
 * ⚠️ 这 22 个模型当前共用同一组保守值，因为上游没给窗口字段；
 *    差异化的前提是拿到真实窗口，别按「感觉」填不同的数。
 */
const STD: ModelInfo = { context: 64000, input: 56000, output: 8192, tools: true, multimodal: false };

export const MODEL_INFO: Record<string, ModelInfo> = {
  "deepseek-v4.1-flash": STD,
  "qwen3.8-max": STD,
  "qwen3.8-flash": STD,
  "doubao-seed-2.1-pro": STD,
  "doubao-seed-2.0-mini": STD,
  "doubao-seed-evolving": STD,
  "glm-5.2": STD,
  "doubao-seed-2.1-turbo": STD,
  "glm-5.3-flash": STD,
  "doubao-seed-2.0-pro": STD,
  "glm-5.3": STD,
  "qwen3.7-max": STD,
  "qwen3.7-flash": STD,
  "doubao-seed-2.0-lite": STD,
  "kimi-k3.1-pro": STD,
  // 图谱课·AI 学伴路：模型由 Dify workflow 固定，工具清单不下发 ⇒ tools=false
  "kg-kimi": { context: 64000, input: 56000, output: 8192, tools: false, multimodal: false },
  "kg-doubao": { context: 64000, input: 56000, output: 8192, tools: false, multimodal: false },
  "kg-tongyi": { context: 64000, input: 56000, output: 8192, tools: false, multimodal: false },
  "kg-wenxin": { context: 64000, input: 56000, output: 8192, tools: false, multimodal: false },
  "kg-deepseek": { context: 64000, input: 56000, output: 8192, tools: false, multimodal: false },
  "kg-damingbai": { context: 64000, input: 56000, output: 8192, tools: false, multimodal: false },
  "kg-bot": { context: 64000, input: 56000, output: 8192, tools: false, multimodal: false },
};

/** 查表；未收录的模型走保守兜底 */
export function modelInfoOf(code: string): ModelInfo {
  const k = String(code || "").toLowerCase();
  return MODEL_INFO[k] ?? DEFAULT_MODEL_INFO;
}

/** 把 "minimal,low,medium,high,max" 切成档位数组（空串 ⇒ 空数组） */
export function effortListOf(v: PyVal): string[] {
  if (typeof v !== "string" || v === "") return [];
  const out: string[] = [];
  for (const p of v.split(",")) {
    const t = p.trim();
    if (t !== "") out.push(t);
  }
  return out;
}

/**
 * 给一条上游模型记录补上 `limit` 与 `capabilities`。
 * ⚠️ **不改原对象**（上游缓存里的 dict 可能是共享的），返回克隆。
 * ⚠️ reasoning 档位直接取该记录自己的 reasoningEffort（不另立一份表，避免漂移）。
 */
export function enrichModelDict(m: PyDict): PyDict {
  const code = m.get("modelCode");
  const info = modelInfoOf(typeof code === "string" ? code : "");
  const out = new PyDict();
  for (const k of m.keys) out.set(k, m.get(k));

  const lim = new PyDict();
  lim.set("context", new PyNum(String(info.context)));
  lim.set("input", new PyNum(String(info.input)));
  lim.set("output", new PyNum(String(info.output)));
  out.set("limit", lim);

  const cap = new PyDict();
  cap.set("tools", info.tools);
  cap.set("multimodal", info.multimodal);
  const rs = new PyDict();
  const efforts = effortListOf(m.get("reasoningEffort"));
  rs.set("supported", efforts.length > 0);
  rs.set("effort", efforts as unknown as PyVal);
  cap.set("reasoning", rs);
  out.set("capabilities", cap);
  return out;
}

// ── ① 客户端预设 ────────────────────────────────────────────────────

export type ClientClass = "opencode" | "kimi-code" | "mcode" | "anthropic-sdk";

export interface ClientPreset {
  id: ClientClass;
  /** 展示名 */
  name: string;
  /** 该客户端读得懂的模型清单形状 */
  modelsShape: "openai" | "anthropic";
  /** 该客户端默认理解的输出上限（它自己也会写死一份，这里只做告知） */
  preferredOutput: number;
  /**
   * 该客户端**实际**从哪里读窗口。这是 2026-12-08 实测出来的关键事实：
   *   - "local_config"：它读自己配置文件里的字段，**不读** /v1/models 的 limit
   *     ⇒ 网关 enrich 出来的 limit 对它**无效**，要生效必须改它的本地配置
   *   - "models_endpoint"：它会用 /v1/models 返回的 limit
   *   - "none"：不做窗口协商（SDK 类，由调用方自己给 max_tokens）
   */
  contextChannel: "local_config" | "models_endpoint" | "none";
  /** contextChannel=local_config 时，本地配置里的窗口字段名（网关只做告知，不读写它） */
  contextField: string;
  /** 该本地配置文件路径（仅作说明用） */
  configPath: string;
  /** 该客户端的压缩/裁剪触发规则（一句话） */
  compactRule: string;
}

/**
 * 四类预设（三家自家 CLI + 通用 Anthropic SDK）。顺序即匹配优先级（更具体的在前）。
 * ⚠️ 三家的窗口**都不走 /v1/models**，各读各的本地配置 ⇒ 见 contextChannel/contextField。
 */
export const CLIENT_PRESETS: ClientPreset[] = [
  {
    id: "opencode",
    name: "opencode",
    modelsShape: "openai",
    preferredOutput: 8192,
    contextChannel: "local_config",
    contextField: "limit.context",
    configPath: "~/.config/opencode/opencode.json",
    compactRule: "仅对已知窗口触发压缩；窗口未知则不压缩",
  },
  {
    id: "kimi-code",
    name: "Kimi Code CLI（Moonshot）",
    modelsShape: "openai",
    preferredOutput: 8192,
    contextChannel: "local_config",
    contextField: "max_context_size",
    configPath: "~/.kimi-code/config.toml",
    compactRule: "达到窗口 85% 或剩余不足 50k 触发压缩",
  },
  {
    id: "mcode",
    name: "MiniMax Code",
    modelsShape: "openai",
    preferredOutput: 8192,
    contextChannel: "local_config",
    contextField: "context",
    configPath: "~/.minimax/config.yaml",
    compactRule: "按 compactionTriggerAt 触发压缩",
  },
  {
    id: "anthropic-sdk",
    name: "Anthropic SDK / Claude Code",
    modelsShape: "anthropic",
    preferredOutput: 8192,
    contextChannel: "none",
    contextField: "",
    configPath: "",
    compactRule: "由调用方自己管窗口",
  },
];

export function presetOf(c: ClientClass): ClientPreset {
  for (const p of CLIENT_PRESETS) if (p.id === c) return p;
  return CLIENT_PRESETS[0];
}

/**
 * 判定客户端类型。纯查表：先看协议端点，再看 UA 指纹，都对不上 ⇒ "unknown"。
 * ⚠️ 结果**只用于能力协商**（模型清单形状 / 窗口告知），绝不用于鉴权、计费、配额。
 */
export function detectClient(path: string, headers: Record<string, string>): ClientClass | "unknown" {
  const ua = String(headers["user-agent"] || "").toLowerCase();
  if (ua.indexOf("opencode") >= 0) return "opencode";
  if (ua.indexOf("claude-code") >= 0 || ua.indexOf("anthropic") >= 0) return "anthropic-sdk";
  if (path.indexOf("/v1/messages") === 0) return "anthropic-sdk";
  const stain = String(headers["x-stainless-lang"] || "").toLowerCase();
  if (stain === "ts" || stain === "python") return "anthropic-sdk";
  return "unknown";
}