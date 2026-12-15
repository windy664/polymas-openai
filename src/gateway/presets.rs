//! presets —— 客户端预设 + 模型能力表（TS `src/gateway/presets.ts` 逐条移植）。
//!
//! ⚠️ 窗口值是**网关侧保守值**，不是上游声明值（上游没有这个字段）。
//! 保守方向是「宁可早压缩，不可超窗」：超窗会截断整轮，早压缩只是多一次摘要。
//!
//! ⭐⭐ 2026-12-13 生产实证：客户端会把 `input` 直接当成自己的上下文窗口用
//! ⇒ 调窗口必须调**这张表**（改客户端配置只会被下一次拉模型清单覆盖回去）。

use std::collections::BTreeMap;

use crate::config::js_trim;
use crate::protocol::pyjson::{PyDict, PyNum, PyVal};

// ── ② 模型能力表 ────────────────────────────────────────────────────

/// 一条上游模型能力记录。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ModelInfo {
    /// 上下文总窗口（token）
    pub context: i64,
    /// 输入上限：留出输出余量后的值
    pub input: i64,
    /// 输出上限（max_tokens 的建议值）
    pub output: i64,
    /// 是否支持工具调用
    pub tools: bool,
    /// 是否支持多模态输入
    pub multimodal: bool,
}

/// 保守兜底：模型不在表里时用它（绝不给出「无上限」这种值）。
pub const DEFAULT_MODEL_INFO: ModelInfo = ModelInfo {
    context: 64000,
    input: 56000,
    output: 8192,
    tools: true,
    multimodal: false,
};

const STD: ModelInfo = DEFAULT_MODEL_INFO;
const KG: ModelInfo = ModelInfo {
    context: 64000,
    input: 56000,
    output: 8192,
    tools: false,
    multimodal: false,
};

/// 逐模型能力表。键一律小写（查表前先 lowercase）。
///
/// ⚠️ 这些模型当前共用同一组保守值，因为上游没给窗口字段；
///    差异化的前提是拿到真实窗口，别按「感觉」填不同的数。
pub static MODEL_INFO: &[(&str, ModelInfo)] = &[
    ("deepseek-v4.1-flash", STD),
    ("qwen3.8-max", STD),
    ("qwen3.8-flash", STD),
    ("doubao-seed-2.1-pro", STD),
    ("doubao-seed-2.0-mini", STD),
    ("doubao-seed-evolving", STD),
    ("glm-5.2", STD),
    ("doubao-seed-2.1-turbo", STD),
    ("glm-5.3-flash", STD),
    ("doubao-seed-2.0-pro", STD),
    ("glm-5.3", STD),
    ("qwen3.7-max", STD),
    ("qwen3.7-flash", STD),
    ("doubao-seed-2.0-lite", STD),
    ("kimi-k3.1-pro", STD),
    // 图谱课·AI 学伴路：模型由 Dify workflow 固定，工具清单不下发 ⇒ tools=false
    ("kg-kimi", KG),
    ("kg-doubao", KG),
    ("kg-tongyi", KG),
    ("kg-wenxin", KG),
    ("kg-deepseek", KG),
    ("kg-damingbai", KG),
    ("kg-bot", KG),
];

/// 查表；未收录的模型走保守兜底。
pub fn model_info_of(code: &str) -> ModelInfo {
    let k = code.to_lowercase();
    MODEL_INFO
        .iter()
        .find(|(name, _)| *name == k)
        .map(|(_, info)| *info)
        .unwrap_or(DEFAULT_MODEL_INFO)
}

/// 把 "minimal,low,medium,high,max" 切成档位数组（空串 ⇒ 空数组）。
///
/// ⚠️ 这里用的 `trim()` 是 **ECMAScript** 语义（TS 写的就是 `.trim()`）。
pub fn effort_list_of(v: &PyVal) -> Vec<String> {
    let PyVal::Str(s) = v else {
        return Vec::new();
    };
    if s.is_empty() {
        return Vec::new();
    }
    let mut out: Vec<String> = Vec::new();
    for p in s.split(',') {
        let t = js_trim(p);
        if !t.is_empty() {
            out.push(t.to_owned());
        }
    }
    out
}

/// 给一条上游模型记录补上 `limit` 与 `capabilities`。
///
/// ⚠️ **不改原对象**（上游缓存里的 dict 可能是共享的），返回克隆。
/// ⚠️ reasoning 档位直接取该记录自己的 reasoningEffort（不另立一份表，避免漂移）。
pub fn enrich_model_dict(m: &PyDict) -> PyDict {
    let code = match m.get("modelCode") {
        Some(PyVal::Str(s)) => s.clone(),
        _ => String::new(),
    };
    let info = model_info_of(&code);
    let mut out = PyDict::new();
    for (k, v) in m.iter() {
        out.set(k.clone(), v.clone());
    }

    let mut lim = PyDict::new();
    lim.set("context", PyVal::Num(PyNum::new(info.context.to_string())));
    lim.set("input", PyVal::Num(PyNum::new(info.input.to_string())));
    lim.set("output", PyVal::Num(PyNum::new(info.output.to_string())));
    out.set("limit", PyVal::Dict(lim));

    let mut cap = PyDict::new();
    cap.set("tools", PyVal::Bool(info.tools));
    cap.set("multimodal", PyVal::Bool(info.multimodal));
    let mut rs = PyDict::new();
    let efforts = effort_list_of(m.get("reasoningEffort").unwrap_or(&PyVal::None));
    rs.set("supported", PyVal::Bool(!efforts.is_empty()));
    rs.set(
        "effort",
        PyVal::List(efforts.into_iter().map(PyVal::Str).collect()),
    );
    cap.set("reasoning", PyVal::Dict(rs));
    out.set("capabilities", PyVal::Dict(cap));
    out
}

// ── ① 客户端预设 ────────────────────────────────────────────────────

/// 客户端类型。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ClientClass {
    Opencode,
    KimiCode,
    Mcode,
    AnthropicSdk,
}

impl ClientClass {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Opencode => "opencode",
            Self::KimiCode => "kimi-code",
            Self::Mcode => "mcode",
            Self::AnthropicSdk => "anthropic-sdk",
        }
    }
}

/// 该客户端从哪读窗口。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ContextChannel {
    LocalConfig,
    ModelsEndpoint,
    None,
}

impl ContextChannel {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::LocalConfig => "local_config",
            Self::ModelsEndpoint => "models_endpoint",
            Self::None => "none",
        }
    }
}

/// 该客户端读得懂的模型清单形状。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ModelsShape {
    Openai,
    Anthropic,
}

impl ModelsShape {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Openai => "openai",
            Self::Anthropic => "anthropic",
        }
    }
}

/// 一类客户端预设。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ClientPreset {
    pub id: ClientClass,
    pub name: &'static str,
    pub models_shape: ModelsShape,
    pub preferred_output: i64,
    pub context_channel: ContextChannel,
    pub context_field: &'static str,
    pub config_path: &'static str,
    pub compact_rule: &'static str,
}

/// 四类预设（三家自家 CLI + 通用 Anthropic SDK）。顺序即匹配优先级（更具体的在前）。
pub static CLIENT_PRESETS: &[ClientPreset] = &[
    ClientPreset {
        id: ClientClass::Opencode,
        name: "opencode",
        models_shape: ModelsShape::Openai,
        preferred_output: 8192,
        context_channel: ContextChannel::LocalConfig,
        context_field: "limit.context",
        config_path: "~/.config/opencode/opencode.json",
        compact_rule: "仅对已知窗口触发压缩；窗口未知则不压缩",
    },
    ClientPreset {
        id: ClientClass::KimiCode,
        name: "Kimi Code CLI（Moonshot）",
        models_shape: ModelsShape::Openai,
        preferred_output: 8192,
        context_channel: ContextChannel::LocalConfig,
        context_field: "max_context_size",
        config_path: "~/.kimi-code/config.toml",
        compact_rule: "达到窗口 85% 或剩余不足 50k 触发压缩",
    },
    ClientPreset {
        id: ClientClass::Mcode,
        name: "MiniMax Code",
        models_shape: ModelsShape::Openai,
        preferred_output: 8192,
        context_channel: ContextChannel::LocalConfig,
        context_field: "context",
        config_path: "~/.minimax/config.yaml",
        compact_rule: "按 compactionTriggerAt 触发压缩",
    },
    ClientPreset {
        id: ClientClass::AnthropicSdk,
        name: "Anthropic SDK / Claude Code",
        models_shape: ModelsShape::Anthropic,
        preferred_output: 8192,
        context_channel: ContextChannel::None,
        context_field: "",
        config_path: "",
        compact_rule: "由调用方自己管窗口",
    },
];

/// 按 id 取预设；找不到 ⇒ 第一条。
pub fn preset_of(c: ClientClass) -> ClientPreset {
    for p in CLIENT_PRESETS {
        if p.id == c {
            return *p;
        }
    }
    CLIENT_PRESETS[0]
}

/// 判定客户端类型。纯查表：先看 UA 指纹，再看协议端点，都对不上 ⇒ `None`（TS "unknown"）。
///
/// ⚠️ 结果**只用于能力协商**（模型清单形状 / 窗口告知），绝不用于鉴权、计费、配额。
pub fn detect_client(path: &str, headers: &BTreeMap<String, String>) -> Option<ClientClass> {
    let get = |k: &str| headers.get(k).cloned().unwrap_or_default();
    let ua = get("user-agent").to_lowercase();
    if ua.contains("opencode") {
        return Some(ClientClass::Opencode);
    }
    if ua.contains("claude-code") || ua.contains("anthropic") {
        return Some(ClientClass::AnthropicSdk);
    }
    if path.starts_with("/v1/messages") {
        return Some(ClientClass::AnthropicSdk);
    }
    let stain = get("x-stainless-lang").to_lowercase();
    if stain == "ts" || stain == "python" {
        return Some(ClientClass::AnthropicSdk);
    }
    None
}
