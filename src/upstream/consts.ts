// consts.ts —— 上游常量（**逐字抄自 polymas_openai.py**）
//
// ⚠️ 上游 URL 在 Python 侧是**硬编码、无 env 可配** ⇒ 这里同样写死，
//    不要顺手做成可配置（影子/抓取方案另议）。
import { homedir } from "node:os";

export const CLOUD_API = "https://cloudapi.polymas.com";
export const ROUTE =
  "https://hike-teaching-center.polymas.com/stu-hike/agent-course-hike/ai-course-center";
/** polymas_openai.py 里 _chat_events 内联写的路径（Python 侧无常量） */
export const CHAT_PATH = "/chatim/v1/robot/chat";
export const ORIGIN = "https://hike-teaching-center.polymas.com";
export const BIZ_CODE = "hike_teach_center";
export const DEFAULT_MODEL = "deepseek-v4.1-flash";

export const SYSTEM_PROMPT_ENV = "POLYMAS_SYSTEM_PROMPT";
/** 上游给「AI 课代表」的人设提示词（照抄前端抓包） */
export const SYSTEM_PROMPT =
  "请先抓取用户核心问题，用口语化表达直接回应，不绕弯；需补充时用简单例子或通俗语言说明、" +
  "避免专业术语，整体语气像朋友聊天般亲切自然，内容精简，让用户易懂且沟通轻松。";
export const TASK_PROMPT =
  "本轮以当前任务为准：若对话记录里有未完成的任务，直接继续执行下一步；" +
  "只有任务确实完成时才给最终答复。";

export const USER_AGENT =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 " +
  "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36";


// ── 图谱课平台（另一套，主机 / 鉴权 / 请求体语法都不同）──
export const KG_AI_RUN = "https://kg-ai-run.upstream.example.com/run/gateway/t";
export const KG_DIFY = "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/dify/v1";
/** DeepSeek 模式（同平台另一条路；⚠️ 实测本账号 500，业务侧未开通） */
export const KG_DEEPSEEK_URL =
  "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/deepseek/deepseek-qa-v2";
export const KG_ORIGIN = "https://upstream-web.upstream.example.com";
export const KG_MAPUID_URL = KG_AI_RUN + "/common/course/get-course-mapUid";
/** 图谱课「AI 学伴」路（能切模型，但不查课程知识库） */
export const KG_ASSISTANT_API = "https://ai-course-assistant-api.upstream.example.com";

export const DEFAULT_SIDECAR_SSH = "sidecar@192.0.2.10";
export const DEFAULT_SIDECAR_CONTAINER = "ru41-sidecar";
export const SIDECAR_CONTAINER_CANDIDATES: readonly string[] = ["ru41-sidecar", "clever_cannon"];

/** 从 sidecar cookie jar 里要哪几个（顺序与 Python 一致） */
export const WANTED_COOKIES: readonly string[] = [
  "ai-poly", "polymas-token", "zhs-jt-cas", "jt-cas",
  "AI-POLY-UINFO", "CASLOGC", "aic-zhs-u", "polymas_locale",
  "hike-polymas-identity",
];

/** Python: os.path.expanduser(~/.local/share/polymas-openai/cookies.json) */
export function defaultCookieFile(): string {
  const home = process.env.HOME || homedir();
  return home + "/.local/share/polymas-openai/cookies.json";
}
