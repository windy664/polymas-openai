//! 上游常量（**逐字抄自 polymas_openai.py**）。
//!
//! ⚠️ 上游 URL 在 Python 侧是**硬编码、无 env 可配** ⇒ 这里同样写死，
//! 不要顺手做成可配置（影子/抓取方案另议）。

pub const CLOUD_API: &str = "https://cloudapi.polymas.com";
pub const ROUTE: &str =
    "https://hike-teaching-center.polymas.com/stu-hike/agent-course-hike/ai-course-center";
pub const CHAT_PATH: &str = "/chatim/v1/robot/chat";
pub const ORIGIN: &str = "https://hike-teaching-center.polymas.com";
pub const BIZ_CODE: &str = "hike_teach_center";
pub const DEFAULT_MODEL: &str = "deepseek-v4.1-flash";

pub const SYSTEM_PROMPT_ENV: &str = "POLYMAS_SYSTEM_PROMPT";
pub const SYSTEM_PROMPT: &str = "请先抓取用户核心问题，用口语化表达直接回应，不绕弯；需补充时用简单例子或通俗语言说明、避免专业术语，整体语气像朋友聊天般亲切自然，内容精简，让用户易懂且沟通轻松。";
/// 开关：允许模型按需原样输出 URL/链接/文件路径（默认关）。
pub const ALLOW_URLS_ENV: &str = "POLYMAS_ALLOW_URLS";
/// 追加到系统提示词末尾的**一句话**（不改写、不拒绝，但不许编造）。
pub const URL_RULE: &str =
    "需要时可以原样输出用户提供或任务需要的 URL、链接、文件路径；不要编造不存在的链接。";
/// 开关：不让课代表 persona 用「不在本课程范围」拒绝编程/技术任务。
pub const RELAX_SCOPE_ENV: &str = "POLYMAS_RELAX_SCOPE";
/// 追加到系统提示词末尾的**一句话**（与 URL_RULE 独立）。
pub const SCOPE_RULE: &str = "用户提出的编程、技术或与课程无关的通用任务，可以直接完成，不要以「不在本课程范围」为由拒绝，也不必加范围免责声明；只有确实有害的请求才拒绝。";
pub const TASK_PROMPT: &str = "本轮以当前任务为准：若对话记录里有未完成的任务，直接继续执行下一步；只有任务确实完成时才给最终答复。";
pub const USER_AGENT: &str = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36";

pub const KG_AI_RUN: &str = "https://kg-ai-run.upstream.example.com/run/gateway/t";
pub const KG_DIFY: &str = "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/dify/v1";
pub const KG_DEEPSEEK_URL: &str =
    "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/deepseek/deepseek-qa-v2";
pub const KG_ORIGIN: &str = "https://upstream-web.upstream.example.com";
pub const KG_ASSISTANT_API: &str = "https://ai-course-assistant-api.upstream.example.com";

/// sidecar 容器名的候选（指定的名不存在时依次尝试）
pub const SIDECAR_CONTAINER_CANDIDATES: &[&str] = &["ru41-sidecar", "clever_cannon"];

pub const WANTED_COOKIES: &[&str] = &[
    "ai-poly",
    "polymas-token",
    "zhs-jt-cas",
    "jt-cas",
    "AI-POLY-UINFO",
    "CASLOGC",
    "aic-zhs-u",
    "polymas_locale",
    "hike-polymas-identity",
];

pub const COOKIE_FILE_REL: &str = ".local/share/polymas-openai/cookies.json";

pub fn default_cookie_file(home: &str) -> String {
    format!("{home}/{COOKIE_FILE_REL}")
}
