//! sse —— Upstream._chat_events 的 SSE 解析（**唯一一份**，一次性/流式共用）。
//!
//! ⚠️ 逐条对齐 Python：
//! 1. 行切分 = **只在 0x0A**（Python 是 `for raw in resp` ⇒ readline；CR 不是边界，
//!    靠后面的 `strip()` 去掉）⇒ 一个 data 行被 TCP 切成两半也必须**拼回一行**；
//! 2. **逐行** decode(utf-8, replace)（不是整缓冲解码）；
//! 3. 触发条件是「**空行 且 ev 为真**」—— ev 为空串（event: 后面没内容）不触发；
//! 4. **先解析再清空**（反过来 ⇒ `json.loads("")` 恒失败 ⇒ 永远不 yield）；
//! 5. 解析失败 ⇒ ev/data 复位后 continue（**不 yield**），但 payload 非空要留痕；
//! 6. 事件名**大小写敏感**：只有 `ANSWER/REASONING/OUT_COMPLETE` 走专用分支；
//! 7. 载荷不是 dict ⇒ Python 在 try 之外调 `o.get` ⇒ AttributeError **向上抛**，整条流中断。

use crate::protocol::pyjson::{PyVal, py_loads, py_slice, py_strip};

pub type SseEvent = (String, String);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SseError {
    /// 载荷不是 dict（Python: `AttributeError: 'list' object has no attribute 'get'`）
    NonDictPayload,
}

impl std::fmt::Display for SseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NonDictPayload => write!(f, "AttributeError: 非 dict 载荷没有 .get"),
        }
    }
}

impl std::error::Error for SseError {}

/// 合成事件名：payload 非空却解析不出 ⇒ 留痕（网关会打进 trace + stderr）。
/// ⭐ 纪律③：原来照搬 Python 是**静默丢弃**，丢一个事件就等于丢一段内容且无留痕。
pub const SSE_PARSE_ERROR_EVENT: &str = "__sse_parse_error__";

#[derive(Debug, Default)]
pub struct SseParser {
    buf: Vec<u8>,
    ev: Option<String>,
    data: Vec<String>,
    pending: Vec<SseEvent>,
}

impl SseParser {
    pub fn new() -> Self {
        Self::default()
    }

    /// 喂一块字节（TCP 分块）；完整行立刻处理。
    pub fn feed(&mut self, chunk: &[u8]) -> Result<(), SseError> {
        self.buf.extend_from_slice(chunk);
        while let Some(nl) = self.buf.iter().position(|b| *b == 0x0a) {
            let line: Vec<u8> = self.buf.drain(..=nl).collect();
            self.handle_line(&line)?;
        }
        Ok(())
    }

    /// EOF：把残留的半行也当一行处理（Python readline 在 EOF 返回残余字节）。
    pub fn flush(&mut self) -> Result<(), SseError> {
        if self.buf.is_empty() {
            return Ok(());
        }
        let line = std::mem::take(&mut self.buf);
        self.handle_line(&line)
    }

    /// 取走已产生的事件（抛错前产生的也在这里）。
    pub fn drain(&mut self) -> Vec<SseEvent> {
        std::mem::take(&mut self.pending)
    }

    /// 调试用：当前累积状态
    pub fn snapshot(&self) -> (Option<String>, Vec<String>) {
        (self.ev.clone(), self.data.clone())
    }

    fn handle_line(&mut self, raw: &[u8]) -> Result<(), SseError> {
        // ⚠️ Python: raw.decode("utf-8", "replace") ⇒ 非法字节落成 U+FFFD
        let decoded = String::from_utf8_lossy(raw);
        let line = py_strip(&decoded).to_owned();
        if line.starts_with("event:") {
            self.ev = Some(py_strip(&py_slice(&line, 6, None)).to_owned());
        } else if line.starts_with("data:") {
            self.data
                .push(py_strip(&py_slice(&line, 5, None)).to_owned());
        } else if line.is_empty() && self.ev.as_deref().is_some_and(|e| !e.is_empty()) {
            // ⚠️ ev 用**真值**判定（空串不触发），不是 is not None
            let name = self.ev.take().unwrap_or_default();
            let raw_payload = self.data.join("\n");
            self.data.clear();
            let parsed = match py_loads(&raw_payload) {
                Ok(v) => v,
                Err(_) => {
                    if !raw_payload.trim().is_empty() {
                        self.pending.push((
                            SSE_PARSE_ERROR_EVENT.to_owned(),
                            py_slice(&raw_payload, 0, Some(200)),
                        ));
                    }
                    return Ok(());
                }
            };
            let PyVal::Dict(o) = parsed else {
                return Err(SseError::NonDictPayload);
            };
            let t = o.get("text").map(|v| match v {
                PyVal::Str(s) => s.clone(),
                _ => String::new(),
            });
            let is_str = matches!(o.get("text"), Some(PyVal::Str(_)));
            let text = t.unwrap_or_default();
            match (name.as_str(), is_str, text.is_empty()) {
                ("ANSWER", true, false) => self.pending.push(("answer".into(), text)),
                ("REASONING", true, false) => self.pending.push(("reasoning".into(), text)),
                ("OUT_COMPLETE", true, false) => self.pending.push(("out_complete".into(), text)),
                _ => self
                    .pending
                    .push((name, if is_str { text } else { String::new() })),
            }
        }
        // ⚠️ 其它行（注释 / 未知前缀 / 无 ev 的空行）**完全不动状态**
        Ok(())
    }
}

/// 喂完所有分块 + EOF，返回事件（出错时保留出错前已产生的事件）。
pub fn parse_sse_chunks(chunks: &[&[u8]]) -> (Vec<SseEvent>, Option<String>) {
    let mut p = SseParser::new();
    let mut error: Option<String> = None;
    for c in chunks {
        if let Err(e) = p.feed(c) {
            error = Some(e.to_string_code().to_owned());
            break;
        }
    }
    if error.is_none() {
        let _ = p.flush();
    }
    (p.drain(), error)
}

impl SseError {
    pub fn to_string_code(&self) -> &'static str {
        match self {
            Self::NonDictPayload => "non_dict_payload",
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ChatOnceResult {
    pub answer: String,
    pub reasoning: String,
    pub events: Vec<String>,
}

/// Python `Upstream._chat_once`：把事件流折叠成 (answer, reasoning, events)。
pub fn chat_once(events: &[SseEvent]) -> ChatOnceResult {
    let mut out = ChatOnceResult::default();
    for (kind, text) in events {
        match kind.as_str() {
            "answer" => out.answer.push_str(text),
            "reasoning" => out.reasoning.push_str(text),
            "out_complete" => {
                // OUT_COMPLETE 带**全量**文本 ⇒ 只在增量没来时兜底
                out.events.push("OUT_COMPLETE".to_owned());
                if out.answer.is_empty() {
                    out.answer = text.clone();
                }
            }
            other => out.events.push(other.to_owned()),
        }
    }
    out
}
