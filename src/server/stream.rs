//! stream —— POST /v1/chat/completions 的**流式**正文流程
//! （TS `src/server/stream.ts`，488 行）。
//!
//! ⚠️ 逐字照搬 Python do_POST 的流式分支，含**每一次** sink.write / flush 与
//!    **每一次**时钟读取（帧的 created 也读时钟 ⇒ 顺序必须一致）。
//!
//! ⭐ 五个必须记住的语义：
//! ① 时钟消耗顺序：每个帧函数各读一次 now()，与 tS/tFirstR/tLastR/tAns/LOG.ms 交织。
//! ② 异常类型名：`upErr = "{pyName}: {msg}"[:200]`。
//! ③ 客户端断开（BrokenPipe / ConnectionReset）⇒ 记 499 + ok=0，**不写错误帧**。
//! ④ think_ms / gap_ms / first_r_ms 用 Python 真值判定（0.0 也算 falsy）。
//! ⑤ 非协议路径的 HOLD = 64 与切分全是**码点**。

use crate::gateway::upstreamclient::UpstreamError;
use crate::openai::frames::{
    openai_chunk, openai_error_frame, openai_finish, openai_tool_call_chunk, openai_usage_chunk,
};
use crate::openai::pydump::encode_utf8_strict;
use crate::openai::tokens::estimate_tokens;
use crate::prompt::retry::{max_retries_for, retry_allowed, retry_ok_for, retry_trigger_of};
use crate::prompt::switches::{broken_retry_arm, retry_max_first_ms};
use crate::protocol::degeneration::{NativeLoopGuard, collapse_stray_closers};
use crate::protocol::index::{JsonDiag, parse_agent_reply_safe, strip_provider_decoration};
use crate::protocol::pyjson::{
    PyDict, PyNum, PyVal, py_dumps, py_len, py_slice, py_strip, py_truthy,
};
use crate::reasoning::gate::ReasoningGate;
use crate::server::chat::{ChatDeps, ChatPrep, ChatPrepResult, err_str, prepare_chat, py_int};
use crate::server::handler::{Response, fmt_stream_events, stream_empty_guard_on};
use crate::server::{StreamEvent, StreamGateway, StreamSignal};

/// 往客户端写字节的出口（判据注入假实现 ⇒ 零网络、不占端口）。
pub trait StreamSink {
    fn send_head(&mut self, status: i64, headers: &[(String, String)]);
    fn write(&mut self, chunk: &[u8]);
    fn flush(&mut self);
    fn close_connection(&mut self);
}

pub trait StreamDeps: ChatDeps {
    /// Python `_env_int("POLYMAS_HEARTBEAT", 0)`。
    fn heartbeat_interval(&self) -> i64;
    /// Python `Handler._send_keepalive()`。
    fn send_keepalive(&self);
    /// Python `_with_heartbeat(gen, on_hb, interval)`；Rust 侧传输同步 ⇒ 默认直通。
    fn with_heartbeat(&self, events: Vec<StreamEvent>, _interval: i64) -> Vec<StreamEvent> {
        events
    }
}

/// Python `type(e).__name__`。
pub fn py_err_name(e: &UpstreamError) -> String {
    e.py_name().to_owned()
}

/// 客户端中途断开（BrokenPipe / ConnectionReset）。
pub fn is_client_gone(e: &UpstreamError) -> bool {
    matches!(
        e,
        UpstreamError::Named(name, _)
            if name == "BrokenPipeError" || name == "ConnectionResetError"
    )
}

fn py_str_of(v: &PyVal) -> String {
    match v {
        PyVal::Str(s) => s.clone(),
        PyVal::None => String::new(),
        other => crate::protocol::pystr::py_str(other),
    }
}

fn pair_events(evs: &[StreamEvent]) -> Vec<(String, String)> {
    // 网关把 `__events__` 已展开成 [(kind, text)]；text 可能是嵌套 [kind, text]
    // （`Gateway.ask_stream` 的哨兵帧就是后者）⇒ 两种形状都认。
    evs.iter()
        .map(|(k, v)| match v {
            PyVal::List(p) if p.len() == 2 => (py_str_of(&p[0]), py_str_of(&p[1])),
            other => (k.clone(), py_str_of(other)),
        })
        .collect()
}

/// 空答复判定 ⇒ 日志用的 error 串（空串 = 没触发）。
pub fn detect_empty_stream(
    emitted: &[String],
    events: Option<&[StreamEvent]>,
    deps: &dyn StreamDeps,
) -> String {
    if !stream_empty_guard_on(&deps.env()) {
        return String::new();
    }
    if !py_strip(&emitted.join("")).is_empty() {
        return String::new();
    }
    let ev_txt = events
        .map(|evs| fmt_stream_events(&pair_events(evs)))
        .unwrap_or_default();
    if ev_txt.is_empty() {
        "empty_answer: 上游未返回任何内容".to_owned()
    } else {
        format!("empty_answer: 上游未返回任何内容（上游事件：{ev_txt}）")
    }
}

// ── 流式状态 ───────────────────────────────────────────────────────────

struct StreamState {
    p: ChatPrep,
    emitted: Vec<String>,
    raw_reasoning: Vec<String>,
    s_kind: String,
    s_ans_chars: usize,
    s_tool_calls: usize,
    s_diag: JsonDiag,
    t_s: f64,
    t_first_r: Option<f64>,
    t_last_r: Option<f64>,
    t_ans: Option<f64>,
    up_err: String,
    client_gone: String,
    finish_reason: String,
    retry_arm: String,
    retried: i64,
    retry_reason: Option<String>,
    retry_first_ms: Option<i64>,
    retry_ok: Option<i64>,
    loop_guard: NativeLoopGuard,
    loop_closers: usize,
    loop_cut: bool,
    r_pending: String,
}

const REASON_HOLD: i64 = 64;
const HOLD: i64 = 64;

impl StreamState {
    fn new(p: ChatPrep, t_s: f64) -> Self {
        let s_kind = if p.compact_lite {
            "summary".to_owned()
        } else {
            String::new()
        };
        Self {
            p,
            emitted: Vec::new(),
            raw_reasoning: Vec::new(),
            s_kind,
            s_ans_chars: 0,
            s_tool_calls: 0,
            s_diag: JsonDiag::new(),
            t_s,
            t_first_r: None,
            t_last_r: None,
            t_ans: None,
            up_err: String::new(),
            client_gone: String::new(),
            finish_reason: "stop".to_owned(),
            retry_arm: "off".to_owned(),
            retried: 0,
            retry_reason: None,
            retry_first_ms: None,
            retry_ok: None,
            loop_guard: NativeLoopGuard::new(0),
            loop_closers: 0,
            loop_cut: false,
            r_pending: String::new(),
        }
    }

    /// 吃一个思考 chunk，返回可立刻下发的安全前缀（已塌陷；可能为空串）。
    fn drain_reasoning(&mut self, chunk: &str) -> String {
        self.r_pending.push_str(chunk);
        self.loop_guard.scan(chunk);
        let (out, n) = collapse_stray_closers(&self.r_pending);
        if n > 0 {
            self.loop_closers += n;
            self.r_pending = out;
        }
        let n = py_len(&self.r_pending) as i64;
        if n <= REASON_HOLD {
            return String::new();
        }
        let head = py_slice(&self.r_pending, 0, Some(n - REASON_HOLD));
        self.r_pending = py_slice(&self.r_pending, n - REASON_HOLD, None);
        head
    }

    fn take_reasoning_tail(&mut self) -> String {
        std::mem::take(&mut self.r_pending)
    }

    fn note_reasoning_visible(&mut self, deps: &dyn StreamDeps) {
        let now = deps.now();
        if self.t_first_r.is_none() {
            self.t_first_r = Some(now);
        }
        self.t_last_r = Some(now);
    }

    /// 单轮取答复：思考实时推给客户端，正文缓冲（agent 协议必须等末尾）。
    fn run_once(
        &mut self,
        gw: &mut dyn StreamGateway,
        deps: &dyn StreamDeps,
        sink: &mut dyn StreamSink,
        question: &str,
    ) -> Result<(String, Option<Vec<StreamEvent>>), UpstreamError> {
        let mut buf: Vec<String> = Vec::new();
        let mut gate = ReasoningGate::new(None);
        let mut up_events: Option<Vec<StreamEvent>> = None;
        let mut stop = false;
        let course = self.p.course.clone();
        let up = self.p.up.clone();
        let read_timeout = deps.heartbeat_interval();
        {
            let mut on = |sig: StreamSignal| -> Result<bool, UpstreamError> {
                match sig {
                    StreamSignal::Idle => {
                        sink.write(b": keep-alive\n\n");
                        sink.flush();
                        Ok(true)
                    }
                    StreamSignal::Event((kind, text)) => {
                        if kind == "__events__" {
                            up_events = match text {
                                PyVal::List(items) => Some(
                                    items
                                        .into_iter()
                                        .filter_map(|it| match it {
                                            PyVal::List(pair) if pair.len() == 2 => {
                                                Some((py_str_of(&pair[0]), pair[1].clone()))
                                            }
                                            _ => None,
                                        })
                                        .collect(),
                                ),
                                _ => None,
                            };
                            return Ok(!stop);
                        }
                        if !py_truthy(&text) {
                            return Ok(!stop);
                        }
                        if kind == "reasoning" {
                            let t = py_str_of(&text);
                            self.raw_reasoning.push(t.clone());
                            let safe = self.drain_reasoning(&t);
                            if self.loop_guard.tripped {
                                self.loop_cut = true;
                                stop = true;
                                return Ok(false);
                            }
                            let keep = if safe.is_empty() {
                                String::new()
                            } else {
                                gate.feed(&strip_provider_decoration(&safe))
                            };
                            if !keep.is_empty() {
                                sink.write(&openai_chunk(&keep, true, deps.now()));
                                sink.flush();
                                self.note_reasoning_visible(deps);
                            }
                        } else {
                            let t = py_str_of(&text);
                            buf.push(t.clone());
                            if self.loop_guard.scan(&t) {
                                self.loop_cut = true;
                                stop = true;
                                return Ok(false);
                            }
                        }
                        Ok(!stop)
                    }
                }
            };
            gw.ask_stream_cb(&course, question, &up, read_timeout, &mut on)?;
        }
        let r_tail = self.take_reasoning_tail();
        if !r_tail.is_empty() {
            let k = gate.feed(&strip_provider_decoration(&r_tail));
            if !k.is_empty() {
                sink.write(&openai_chunk(&k, true, deps.now()));
                sink.flush();
                self.note_reasoning_visible(deps);
            }
        }
        let tail = gate.flush();
        if !tail.is_empty() {
            sink.write(&openai_chunk(&tail, true, deps.now()));
            sink.flush();
        }
        let (full, n) = collapse_stray_closers(&buf.join(""));
        self.loop_closers += n;
        Ok((full, up_events))
    }
}

/// 流式正文（stream=true）。
///
/// 返回 `Ok(Some(resp))` ⇒ **早退**（前置段的 502 等），由调用方按普通 JSON 写出；
/// `Ok(None)` ⇒ 已全部写进 sink（含 `data: [DONE]` 与 close）。
pub fn handle_chat_stream(
    gw: &mut dyn StreamGateway,
    body: &PyDict,
    deps: &dyn StreamDeps,
    sink: &mut dyn StreamSink,
) -> Result<Option<Response>, UpstreamError> {
    let r = prepare_chat(gw, body, deps)?;
    let p = match r {
        ChatPrepResult::Early(resp) => return Ok(Some(resp)),
        ChatPrepResult::Prep(p) => *p,
    };

    sink.send_head(
        200,
        &[
            (
                "Content-Type".to_owned(),
                "text/event-stream; charset=utf-8".to_owned(),
            ),
            ("Cache-Control".to_owned(), "no-cache".to_owned()),
            ("Connection".to_owned(), "close".to_owned()),
        ],
    );

    let t_s = deps.now();
    let mut st = StreamState::new(p, t_s);

    let outcome: Result<(), UpstreamError> = (|| {
        if st.p.proto_mode {
            // ⭐⭐ agent 流式：上游内容**必须缓冲**（JSON 只有末尾才完整）。
            let t0s = deps.now();
            let q = st.p.question.clone();
            let mut akind = "text".to_owned();
            let mut aval: PyVal = PyVal::Str(String::new());
            let mut up_events: Option<Vec<StreamEvent>> = None;
            for attempt in 0..3i64 {
                let (full, evs) = st.run_once(gw, deps, sink, &q)?;
                up_events = evs;
                let mut d2 = JsonDiag::new();
                let outcome = parse_agent_reply_safe(
                    &full,
                    &st.p.allowed,
                    &mut d2,
                    Some(&st.p.specs),
                    matches!(st.p.proto_repair.as_str(), "on" | "a"),
                );
                match outcome {
                    crate::protocol::index::ParseOutcome::Calls(calls) => {
                        akind = "calls".to_owned();
                        aval = PyVal::List(
                            calls
                                .into_iter()
                                .map(|c| PyVal::List(vec![PyVal::Str(c.name), PyVal::Str(c.args)]))
                                .collect(),
                        );
                    }
                    crate::protocol::index::ParseOutcome::Text(t) => {
                        akind = "text".to_owned();
                        aval = PyVal::Str(t);
                    }
                }
                st.s_diag.0.clear();
                for (k, v) in d2.0.iter() {
                    st.s_diag.set(k, v.clone());
                }
                let calls = calls_of(&aval);
                let trig = retry_trigger_of(
                    Some(&st.s_diag),
                    &calls,
                    &st.p.specs,
                    akind == "text" && py_strip(&py_str_of(&aval)).is_empty(),
                );
                let Some(trig) = trig else { break };
                if attempt >= max_retries_for(Some(&trig.reason)) {
                    break;
                }
                let first_ms = ((deps.now() - t0s) * 1000.0).trunc() as i64;
                st.retry_arm = broken_retry_arm(&deps_env(deps)).as_str().to_owned();
                if !retry_allowed(&st.retry_arm, first_ms, retry_max_first_ms(&deps_env(deps))) {
                    break;
                }
                st.retried = attempt + 1;
                st.retry_reason = Some(trig.reason.clone());
                st.retry_first_ms = Some(first_ms);
                {
                    let mut ex = PyDict::new();
                    ex.set("agent", PyVal::Bool(true));
                    ex.set("reason", PyVal::Str(trig.reason.clone()));
                    gw.trace("retry", &q, Some(&ex));
                }
            }
            if st.retried > 0 {
                let calls = calls_of(&aval);
                st.retry_ok = Some(retry_ok_for(
                    &akind,
                    &calls,
                    &st.p.specs,
                    akind == "text" && !py_strip(&py_str_of(&aval)).is_empty(),
                    st.s_diag.get("proto_broken").is_some_and(py_truthy),
                ));
            }
            st.t_ans = Some(deps.now());
            st.s_kind = akind.clone();
            st.s_ans_chars = match &aval {
                PyVal::List(v) => v.len(),
                other => py_len(&py_str_of(other)),
            };
            st.s_tool_calls = match &aval {
                PyVal::List(v) if akind == "calls" => v.len(),
                _ => 0,
            };
            deps.speed_record(
                &st.p.up,
                deps.now() - t0s,
                akind == "calls" || !py_strip(&py_str_of(&aval)).is_empty(),
                Some(akind == "calls"),
                Some(py_len(&st.p.question) as i64),
            );
            if akind == "calls" {
                let keep = match st.s_diag.get("answer_text") {
                    Some(PyVal::Str(s)) => s.clone(),
                    _ => String::new(),
                };
                if py_truthy(&PyVal::Str(keep.clone())) {
                    st.emitted.push(keep.clone());
                    sink.write(&openai_chunk(&keep, false, deps.now()));
                    sink.flush();
                }
                let stamp = deps.now_ns();
                st.emitted.push(py_dumps(&aval).unwrap_or_default());
                let calls = calls_of(&aval);
                for (i, call) in calls.iter().enumerate() {
                    sink.write(&openai_tool_call_chunk(
                        i as i64,
                        &format!("call_{i}_{stamp}"),
                        &call.name,
                        "",
                        deps.now(),
                    ));
                    sink.write(&openai_tool_call_chunk(
                        i as i64,
                        "",
                        "",
                        &call.args,
                        deps.now(),
                    ));
                }
                st.finish_reason = "tool_calls".to_owned();
            } else if st.s_diag.get("proto_broken").is_some_and(py_truthy)
                && !st.s_diag.get("proto_degraded").is_some_and(py_truthy)
            {
                st.up_err = format!(
                    "truncated_tool_call: 上游工具调用不完整，已拒绝执行（{}）",
                    py_str_of(st.s_diag.get("proto_shape").unwrap_or(&PyVal::None))
                );
            } else {
                if py_truthy(&aval) {
                    let txt = strip_provider_decoration(&py_str_of(&aval));
                    st.emitted.push(txt.clone());
                    sink.write(&openai_chunk(&txt, false, deps.now()));
                }
            }
            let empty_err = detect_empty_stream(&st.emitted, up_events.as_deref(), deps);
            if !empty_err.is_empty() && st.up_err.is_empty() {
                st.up_err = empty_err;
            }
        } else {
            // ★ 真流式：上游吐一段就转一段（尾巴留 64 码点再发）。
            let mut pending = String::new();
            let mut up_events: Option<Vec<StreamEvent>> = None;
            let mut stop = false;
            let course = st.p.course.clone();
            let question = st.p.question.clone();
            let up = st.p.up.clone();
            let read_timeout = deps.heartbeat_interval();
            {
                let mut on = |sig: StreamSignal| -> Result<bool, UpstreamError> {
                    match sig {
                        StreamSignal::Idle => {
                            sink.write(b": keep-alive\n\n");
                            sink.flush();
                            Ok(true)
                        }
                        StreamSignal::Event((kind, text)) => {
                            if kind == "__events__" {
                                up_events = match text {
                                    PyVal::List(items) => Some(
                                        items
                                            .into_iter()
                                            .filter_map(|it| match it {
                                                PyVal::List(pair) if pair.len() == 2 => {
                                                    Some((py_str_of(&pair[0]), pair[1].clone()))
                                                }
                                                _ => None,
                                            })
                                            .collect(),
                                    ),
                                    _ => None,
                                };
                                return Ok(!stop);
                            }
                            if !py_truthy(&text) {
                                return Ok(!stop);
                            }
                            if kind == "reasoning" {
                                let t = py_str_of(&text);
                                st.raw_reasoning.push(t.clone());
                                let safe = st.drain_reasoning(&t);
                                if st.loop_guard.tripped {
                                    st.loop_cut = true;
                                    stop = true;
                                    return Ok(false);
                                }
                                let out = if safe.is_empty() {
                                    String::new()
                                } else {
                                    strip_provider_decoration(&safe)
                                };
                                if !out.is_empty() {
                                    sink.write(&openai_chunk(&out, true, deps.now()));
                                    sink.flush();
                                    st.note_reasoning_visible(deps);
                                }
                                return Ok(!stop);
                            }
                            let t = py_str_of(&text);
                            pending.push_str(&t);
                            if st.loop_guard.scan(&t) {
                                st.loop_cut = true;
                                stop = true;
                                return Ok(false);
                            }
                            let (out, n) = collapse_stray_closers(&pending);
                            if n > 0 {
                                st.loop_closers += n;
                                pending = out;
                            }
                            let n = py_len(&pending) as i64;
                            if n > HOLD {
                                let head = py_slice(&pending, 0, Some(n - HOLD));
                                pending = py_slice(&pending, n - HOLD, None);
                                let h2 = strip_provider_decoration(&head);
                                if !h2.is_empty() {
                                    st.emitted.push(h2.clone());
                                    sink.write(&openai_chunk(&h2, false, deps.now()));
                                    sink.flush();
                                }
                            }
                            Ok(!stop)
                        }
                    }
                };
                gw.ask_stream_cb(&course, &question, &up, read_timeout, &mut on)?;
            }
            let r_tail2 = st.take_reasoning_tail();
            if !r_tail2.is_empty() {
                let out = strip_provider_decoration(&r_tail2);
                if !out.is_empty() {
                    sink.write(&openai_chunk(&out, true, deps.now()));
                    sink.flush();
                    st.note_reasoning_visible(deps);
                }
            }
            let tail2 = strip_provider_decoration(&pending);
            if !tail2.is_empty() {
                st.emitted.push(tail2.clone());
                sink.write(&openai_chunk(&tail2, false, deps.now()));
                sink.flush();
            }
            st.t_ans = Some(deps.now());
            st.s_ans_chars = py_len(&st.emitted.join(""));
            deps.speed_record(
                &st.p.up,
                st.t_ans.unwrap_or(0.0) - st.t_s,
                !py_strip(&st.emitted.join("")).is_empty(),
                Some(false),
                Some(py_len(&st.p.question) as i64),
            );
            let empty_err = detect_empty_stream(&st.emitted, up_events.as_deref(), deps);
            if !empty_err.is_empty() {
                st.up_err = empty_err;
            }
        }
        Ok(())
    })();

    if let Err(e) = outcome {
        if is_client_gone(&e) {
            st.client_gone = format!(
                "client_gone: {}: {}",
                py_err_name(&e),
                py_slice(&err_str(&e), 0, Some(80))
            );
        } else {
            st.up_err = py_slice(
                &format!("{}: {}", py_err_name(&e), err_str(&e)),
                0,
                Some(200),
            );
        }
    }

    finish_and_log(gw, &mut st, deps, sink);
    sink.close_connection();
    Ok(None)
}

/// 收尾帧 + 请求日志（从 `handle_chat_stream` 抽出，2026-12-18）。
///
/// ⚠️ 顺序敏感：错误帧/正常帧 → usage → [DONE] → 请求日志。
///    `close_connection()` 留在调用方（它属于传输，不属于「收尾」）。
fn finish_and_log(
    gw: &mut dyn StreamGateway,
    st: &mut StreamState,
    deps: &dyn StreamDeps,
    sink: &mut dyn StreamSink,
) {
    // ── 收尾帧 ──
    if !st.raw_reasoning.is_empty() {
        let mut ex = PyDict::new();
        ex.set("agent", PyVal::Bool(st.p.agent_mode));
        ex.set("model", PyVal::Str(st.p.up.clone()));
        gw.trace("reasoning", &st.raw_reasoning.join(""), Some(&ex));
    }
    // ⭐ 2026-12-17：空答复留痕 —— 上游到底回了什么（只进 trace，绝不进客户端）。
    //   生产 125 条「200 但零事件」无法区分「空流 / 限流 / 审核 / 非 SSE JSON」。
    if st.up_err.starts_with("empty_answer") {
        let d = crate::gateway::updiag::snapshot();
        if d.active {
            let mut ex = PyDict::new();
            ex.set("status", PyVal::Num(PyNum::new(d.status.to_string())));
            ex.set("bytes", PyVal::Num(PyNum::new(d.bytes.to_string())));
            ex.set("events", PyVal::Num(PyNum::new(d.events.to_string())));
            ex.set("content_type", PyVal::Str(d.content_type.clone()));
            ex.set("head_truncated", PyVal::Bool(d.head_truncated));
            gw.trace("upstream_raw", &d.head_text(), Some(&ex));
            // 机读字段集不变：形状拼在 error 值里（客户端只拿 code/msg）
            st.up_err = format!("{}（{}）", st.up_err, d.shape());
        }
    }
    if !st.up_err.is_empty() {
        let code = if st.up_err.starts_with("empty_answer") {
            if st.s_diag.get("proto_broken").is_some_and(py_truthy) {
                "truncated_tool_call"
            } else {
                "empty_answer"
            }
        } else if st.up_err.starts_with("truncated_tool_call") {
            "truncated_tool_call"
        } else {
            "upstream_error"
        };
        let msg = match code {
            "empty_answer" => "upstream returned no content",
            "truncated_tool_call" => "upstream tool call was truncated; not executed",
            _ => "upstream error",
        };
        sink.write(&openai_error_frame(code, msg));
        sink.flush();
    } else {
        sink.write(&openai_finish(&st.finish_reason, deps.now()));
        let usage =
            crate::openai::tokens::usage_for(Some(&st.p.question), Some(&st.emitted.join("")));
        sink.write(&openai_usage_chunk(&PyVal::Dict(usage), deps.now()));
        sink.flush();
        sink.write(&encode_utf8_strict("data: [DONE]\n\n"));
        sink.flush();
    }

    // ── 请求日志 ──
    let vis = st.emitted.join("");
    let mut f = PyDict::new();
    f.set("model", PyVal::Str(st.p.model.clone()));
    f.set("course", PyVal::Str(st.p.course.clone()));
    f.set("upstream", PyVal::Str(st.p.up.clone()));
    f.set("agent", py_int(if st.p.agent_mode { 1 } else { 0 }));
    f.set("stream", py_int(1));
    f.set("auto", py_int(st.p.auto_flag));
    f.set("ct", py_int(if st.p.clean_time.is_empty() { 0 } else { 1 }));
    f.set("idle_reset", py_int(if st.p.idle_reset { 1 } else { 0 }));
    f.set(
        "idle_gap_s",
        match st.p.idle_gap_sec {
            Some(g) => PyVal::Num(PyNum::new(crate::openai::pydump::py_float_repr(g))),
            None => PyVal::None,
        },
    );
    f.set("oldproto_stripped", py_int(st.p.old_proto_stripped as i64));
    f.set("native_stripped", py_int(st.p.native_stripped as i64));
    f.set(
        "native_loop_closers",
        if st.loop_closers > 0 {
            py_int(st.loop_closers as i64)
        } else {
            PyVal::None
        },
    );
    f.set(
        "native_loop_cut",
        if st.loop_cut { py_int(1) } else { PyVal::None },
    );
    f.set(
        "proto_family",
        if st.p.family.as_str().is_empty() {
            PyVal::None
        } else {
            PyVal::Str(st.p.family.as_str().to_owned())
        },
    );
    f.set("kimi_hist", PyVal::Str(st.p.kimi_hist.clone()));
    f.set(
        "kimi_hist_fallback",
        st.p.kimi_hist_diag
            .get("kimi_hist_fallback")
            .cloned()
            .unwrap_or(PyVal::None),
    );
    f.set(
        "kimi_hist_converted",
        st.p.kimi_hist_diag
            .get("kimi_hist_converted")
            .cloned()
            .unwrap_or_else(|| py_int(0)),
    );
    f.set(
        "kimi_hist_broken",
        st.p.kimi_hist_diag
            .get("kimi_hist_broken")
            .cloned()
            .unwrap_or_else(|| py_int(0)),
    );
    f.set(
        "ms",
        py_int(((deps.now() - st.t_s) * 1000.0).trunc() as i64),
    );
    let status = if !st.up_err.is_empty() {
        502
    } else if !st.client_gone.is_empty() {
        499
    } else {
        200
    };
    f.set("status", py_int(status));
    f.set("ok", py_int(if status == 200 { 1 } else { 0 }));
    f.set(
        "error",
        if !st.up_err.is_empty() {
            PyVal::Str(st.up_err.clone())
        } else if !st.client_gone.is_empty() {
            PyVal::Str(st.client_gone.clone())
        } else {
            PyVal::None
        },
    );
    f.set("prompt_chars", py_int(py_len(&st.p.question) as i64));
    f.set("answer_chars", py_int(st.s_ans_chars as i64));
    f.set(
        "reasoning_chars",
        py_int(py_len(&st.raw_reasoning.join("")) as i64),
    );
    f.set("tokens_in", py_int(estimate_tokens(Some(&st.p.question))));
    f.set("tokens_out", py_int(estimate_tokens(Some(&vis))));
    f.set("finish", PyVal::Str(st.finish_reason.clone()));
    f.set("kind", PyVal::Str(st.s_kind.clone()));
    f.set("tool_calls", py_int(st.s_tool_calls as i64));
    f.set(
        "proto_broken",
        py_int(if st.s_diag.get("proto_broken").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    f.set(
        "truncated",
        py_int(if st.s_diag.get("truncated").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    f.set(
        "stripped",
        py_int(if st.s_diag.get("stripped").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    for k in ["proto_recovered", "proto_rescue"] {
        f.set(k, st.s_diag.get(k).cloned().unwrap_or(PyVal::None));
    }
    f.set(
        "proto_degraded",
        py_int(if st.s_diag.get("proto_degraded").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    for k in [
        "bare_keys",
        "proto_shape",
        "native_family",
        "native_outer_closed",
        "native_tail_truncated",
        "native_tag_onesided",
        "native_name_inferred",
        "native_name_ambiguous",
        "tool_names",
        "json_keys",
    ] {
        f.set(k, st.s_diag.get(k).cloned().unwrap_or(PyVal::None));
    }
    f.set(
        "loose_json",
        py_int(if st.s_diag.get("loose_json").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    f.set("proto_repair", PyVal::Str(st.p.proto_repair.clone()));
    for k in ["proto_normalized", "proto_repaired"] {
        f.set(k, st.s_diag.get(k).cloned().unwrap_or(PyVal::None));
    }
    f.set("retry", py_int(st.retried));
    f.set("retry_arm", PyVal::Str(st.retry_arm.clone()));
    f.set(
        "retry_reason",
        match st.retry_reason.clone() {
            Some(s) => PyVal::Str(s),
            None => PyVal::None,
        },
    );
    f.set(
        "retry_first_ms",
        match st.retry_first_ms {
            Some(n) => py_int(n),
            None => PyVal::None,
        },
    );
    f.set(
        "retry_ok",
        match st.retry_ok {
            Some(n) => py_int(n),
            None => PyVal::None,
        },
    );
    f.set(
        "think_ms",
        match (st.t_first_r, st.t_last_r) {
            (Some(a), Some(b)) if a != 0.0 && b != 0.0 => py_int(((b - a) * 1000.0).trunc() as i64),
            _ => PyVal::None,
        },
    );
    f.set(
        "gap_ms",
        match (st.t_ans, st.t_last_r) {
            (Some(a), Some(b)) if a != 0.0 && b != 0.0 => py_int(((a - b) * 1000.0).trunc() as i64),
            _ => PyVal::None,
        },
    );
    f.set(
        "first_r_ms",
        match st.t_first_r {
            Some(a) if a != 0.0 => py_int(((a - st.t_s) * 1000.0).trunc() as i64),
            _ => PyVal::None,
        },
    );
    deps.log_request(&f);
}

fn calls_of(val: &PyVal) -> Vec<crate::protocol::tags::Call> {
    val.as_list()
        .map(|l| {
            l.iter()
                .filter_map(|c| match c {
                    PyVal::List(pair) if pair.len() == 2 => Some(crate::protocol::tags::Call {
                        name: py_str_of(&pair[0]),
                        args: py_str_of(&pair[1]),
                    }),
                    _ => None,
                })
                .collect()
        })
        .unwrap_or_default()
}

fn deps_env(deps: &dyn StreamDeps) -> crate::config::MapEnv {
    let mut e = crate::config::MapEnv::new();
    for (k, v) in deps.env() {
        e = e.with(&k, &v);
    }
    e
}
