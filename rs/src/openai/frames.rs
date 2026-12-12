//! OpenAI 兼容层的**响应帧构造**（TS `src/openai/frames.ts` /
//! Python `polymas_openai.py` 第 2845~2931 行）。
//!
//! ⭐ 全部是纯函数：只产出 bytes，不碰 socket、不碰上游。
//! ⚠️ `created` 在生产里是 `int(time.time())` ⇒ 时钟**必须可注入**：
//!    这里让调用方直接传「秒」，函数内部按 Python `int()` 截断（`py_int_num`），
//!    判据才能冻结时间逐字节对拍。
//! ⚠️ 键序必须与 Python 逐字一致：id / object / created / model / choices / usage。

use crate::openai::pydump::{encode_utf8_strict, py_int_num};
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_dumps, py_dumps_compact};

pub const FRAME_ID: &str = "chatcmpl-polymas";
pub const FRAME_OBJECT: &str = "chat.completion.chunk";
pub const FRAME_MODEL: &str = "polymas";
/// `to_openai_stream` 的切块宽度（Python: `re.findall(r"[\s\S]{1,40}")`）
pub const STREAM_CHUNK_CHARS: usize = 40;

fn base_frame(created_secs: f64) -> PyDict {
    let mut d = PyDict::new();
    d.set("id", PyVal::Str(FRAME_ID.to_owned()));
    d.set("object", PyVal::Str(FRAME_OBJECT.to_owned()));
    d.set(
        "created",
        PyVal::Num(PyNum::from_i64(py_int_num(created_secs))),
    );
    d.set("model", PyVal::Str(FRAME_MODEL.to_owned()));
    d
}

fn choice_of(delta: PyDict, finish_reason: PyVal) -> PyDict {
    let mut c = PyDict::new();
    c.set("index", PyVal::Num(PyNum::from_i64(0)));
    c.set("delta", PyVal::Dict(delta));
    c.set("finish_reason", finish_reason);
    c
}

/// `data: {json}\n\n`（帧的序列化在这里收口，所有帧都必须走它）
fn frame_bytes(chunk: &PyDict) -> Vec<u8> {
    let mut s = String::from("data: ");
    s.push_str(&py_dumps(&PyVal::Dict(chunk.clone())).expect("帧里只有 i64 / str，dumps 不会失败"));
    s.push_str("\n\n");
    encode_utf8_strict(&s)
}

/// Python `_openai_chunk(piece, reasoning=False)`
pub fn openai_chunk(piece: &str, reasoning: bool, created_secs: f64) -> Vec<u8> {
    let mut delta = PyDict::new();
    let key = if reasoning {
        "reasoning_content"
    } else {
        "content"
    };
    delta.set(key, PyVal::Str(piece.to_owned()));
    let mut chunk = base_frame(created_secs);
    chunk.set(
        "choices",
        PyVal::List(vec![PyVal::Dict(choice_of(delta, PyVal::None))]),
    );
    frame_bytes(&chunk)
}

/// Python `_openai_done()`
pub fn openai_done(created_secs: f64) -> Vec<u8> {
    let mut chunk = base_frame(created_secs);
    chunk.set(
        "choices",
        PyVal::List(vec![PyVal::Dict(choice_of(
            PyDict::new(),
            PyVal::Str("stop".to_owned()),
        ))]),
    );
    frame_bytes(&chunk)
}

/// Python `_openai_finish(reason)`
pub fn openai_finish(reason: &str, created_secs: f64) -> Vec<u8> {
    let mut chunk = base_frame(created_secs);
    chunk.set(
        "choices",
        PyVal::List(vec![PyVal::Dict(choice_of(
            PyDict::new(),
            PyVal::Str(reason.to_owned()),
        ))]),
    );
    frame_bytes(&chunk)
}

/// Python `_openai_usage_chunk(usage)`（⚠️ `choices` 是**空数组**，且 usage 在 choices **之后**）
pub fn openai_usage_chunk(usage: &PyVal, created_secs: f64) -> Vec<u8> {
    let mut chunk = base_frame(created_secs);
    chunk.set("choices", PyVal::List(Vec::new()));
    chunk.set("usage", usage.clone());
    frame_bytes(&chunk)
}

/// Python `_openai_tool_call_chunk(index, call_id, name="", arguments="")`
///
/// ⚠️ 条件字段逐分支照搬：
///   · `name` 空 ⇒ 不写 name；`arguments` 空 ⇒ 不写 arguments
///   · `call_id` 空 ⇒ 不写 id / type；func 空 ⇒ 不写 function
pub fn openai_tool_call_chunk(
    index: i64,
    call_id: &str,
    name: &str,
    args: &str,
    created_secs: f64,
) -> Vec<u8> {
    let mut func = PyDict::new();
    if !name.is_empty() {
        func.set("name", PyVal::Str(name.to_owned()));
    }
    if !args.is_empty() {
        func.set("arguments", PyVal::Str(args.to_owned()));
    }
    let mut tc = PyDict::new();
    tc.set("index", PyVal::Num(PyNum::from_i64(index)));
    if !call_id.is_empty() {
        tc.set("id", PyVal::Str(call_id.to_owned()));
        tc.set("type", PyVal::Str("function".to_owned()));
    }
    if !func.is_empty() {
        tc.set("function", PyVal::Dict(func));
    }
    let mut delta = PyDict::new();
    delta.set("tool_calls", PyVal::List(vec![PyVal::Dict(tc)]));
    let mut chunk = base_frame(created_secs);
    chunk.set(
        "choices",
        PyVal::List(vec![PyVal::Dict(choice_of(delta, PyVal::None))]),
    );
    frame_bytes(&chunk)
}

/// Python `re.findall(r"[\s\S]{1,40}", s)` 的等价物。
///
/// ⚠️⚠️ 两件事必须做对：
///   ① **按码点**切（Python 的 `.` 与 `[\s\S]` 都吃码点；emoji 在 Python 里是 1 个字符）
///   ② **含换行**（用 `.` 会静默吃掉换行 ⇒ 实测 118018 字符 → 114015）
pub fn chunk_by_code_points(s: &str, size: usize) -> Vec<String> {
    let cps: Vec<char> = s.chars().collect();
    if size == 0 {
        return Vec::new();
    }
    let mut out = Vec::new();
    let mut i = 0;
    while i < cps.len() {
        let end = (i + size).min(cps.len());
        out.push(cps[i..end].iter().collect());
        i = end;
    }
    out
}

/// Python `to_openai_stream(answer)`
pub fn to_openai_stream(answer: &str, created_secs: f64) -> Vec<Vec<u8>> {
    let found = chunk_by_code_points(answer, STREAM_CHUNK_CHARS);
    // ⚠️ Python: `re.findall(...) or [answer]` ⇒ 空串时 findall 是 [] ⇒ 退化成 [""]
    let pieces = if found.is_empty() {
        vec![answer.to_owned()]
    } else {
        found
    };
    let mut out: Vec<Vec<u8>> = pieces
        .iter()
        .map(|p| openai_chunk(p, false, created_secs))
        .collect();
    out.push(openai_done(created_secs));
    out.push(encode_utf8_strict("data: [DONE]\n\n"));
    out
}

/// 流式**失败帧**（OpenAI 风格的 error 对象）。
///
/// ⛔ 2026-12-06 用户要求：失败时**不许**往 content 里写网关说明（会被 agent 存进历史
///    ⇒ 污染上下文）。失败只走这一帧；账目（上游事件 / 异常类名 / 原始报错）只进日志。
///
/// ⚠️ JS 的 `JSON.stringify` **不带空格** ⇒ 这里必须用紧凑分隔符，不能用 `py_dumps`。
pub fn openai_error_frame(code: &str, message: &str) -> Vec<u8> {
    let mut err = PyDict::new();
    err.set("message", PyVal::Str(message.to_owned()));
    err.set("type", PyVal::Str("upstream_error".to_owned()));
    err.set("code", PyVal::Str(code.to_owned()));
    let mut root = PyDict::new();
    root.set("error", PyVal::Dict(err));
    let mut s = String::from("data: ");
    s.push_str(&py_dumps_compact(&PyVal::Dict(root)).expect("error 帧只有 str，dumps 不会失败"));
    s.push_str("\n\n");
    encode_utf8_strict(&s)
}
