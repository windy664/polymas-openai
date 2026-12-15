//! 图谱课（mapCourse）上游 —— 与课代表**完全不同的平台**。
//!
//! ⚠️ 域名在仓库里是**脱敏占位**；真域名只放本机 env（600）：
//!    `POLYMAS_KG_HAS_URL` / `POLYMAS_KG_AI_RUN` / `POLYMAS_KG_ASSISTANT_API` /
//!    `POLYMAS_KG_ORIGIN` / `POLYMAS_KG_DIFY` / `POLYMAS_KG_DEEPSEEK_URL`
//!
//! 本模块先落「mapUid」这一段（labc(6) 密钥包 → secretStr → POST get-course-mapUid）；
//! AI 学伴 / Dify 聊天在后续段里接。

use crate::gateway::upstreamclient::{Net, UpstreamError};
use crate::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads, py_str, py_truthy};
use crate::upstream::config::UpstreamConfig;
use crate::upstream::consts::USER_AGENT;
use crate::upstream::headers::HeaderList;
use crate::upstream::http::PostRequest;
use crate::upstream::kgcrypto::{KgError, secret_str};

pub fn kg_ai_run() -> String {
    std::env::var("POLYMAS_KG_AI_RUN")
        .unwrap_or_else(|_| "https://kg-ai-run.upstream.example.com/run/gateway/t".to_owned())
}

pub fn kg_assistant_api() -> String {
    std::env::var("POLYMAS_KG_ASSISTANT_API")
        .unwrap_or_else(|_| "https://ai-course-assistant-api.upstream.example.com".to_owned())
}

pub fn kg_dify() -> String {
    std::env::var("POLYMAS_KG_DIFY").unwrap_or_else(|_| {
        "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/dify/v1".to_owned()
    })
}

pub fn kg_deepseek_url() -> String {
    std::env::var("POLYMAS_KG_DEEPSEEK_URL").unwrap_or_else(|_| {
        "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/deepseek/deepseek-qa-v2"
            .to_owned()
    })
}

pub fn kg_origin() -> String {
    std::env::var("POLYMAS_KG_ORIGIN")
        .unwrap_or_else(|_| "https://upstream-web.upstream.example.com".to_owned())
}

fn kg_headers(cfg: &UpstreamConfig, sse: bool) -> HeaderList {
    let origin = kg_origin();
    vec![
        ("Cookie".to_owned(), cfg.cookie.clone()),
        ("Authorization".to_owned(), cfg.cas_token.clone()),
        ("Content-Type".to_owned(), "application/json".to_owned()),
        (
            "accept".to_owned(),
            if sse {
                "text/event-stream".to_owned()
            } else {
                "application/json, text/plain, */*".to_owned()
            },
        ),
        ("Origin".to_owned(), origin.clone()),
        ("Referer".to_owned(), format!("{origin}/")),
        ("User-Agent".to_owned(), USER_AGENT.to_owned()),
    ]
}

/// Python `MapCourse.map_info(course_id)`：加密 `{courseId}` → POST → `data`（含 mapUid）。
pub fn map_info(
    net: &mut dyn Net,
    cfg: &UpstreamConfig,
    blob_b64: &str,
    course_id: &str,
) -> Result<PyDict, KgError> {
    let mut params = PyDict::new();
    params.set("courseId", PyVal::Str(course_id.to_owned()));
    let secret = secret_str(&PyVal::Dict(params), blob_b64)?;
    let date = (crate::upstream::kg::now_ms()).to_string();
    let url = format!(
        "{}/common/course/get-course-mapUid?secretStr={}&date={}",
        kg_ai_run(),
        crate::gateway::upstreamclient::encode_uri_component(&secret),
        date
    );
    let mut body = PyDict::new();
    body.set("courseId", PyVal::Str(course_id.to_owned()));
    let body_text = py_dumps(&PyVal::Dict(body)).unwrap_or_default();
    let req = PostRequest {
        url,
        headers: kg_headers(cfg, false),
        body: Some(body_text.into_bytes()),
        timeout: cfg.kg_timeout,
    };
    let resp = net
        .post(&req)
        .map_err(|e: UpstreamError| KgError::Kg(format!("{e:?}")))?;
    if resp.status != 200 {
        return Err(KgError::Kg(format!("mapUid HTTP {}", resp.status)));
    }
    let text = String::from_utf8_lossy(&resp.body).into_owned();
    let obj = py_loads(&text).map_err(|e| KgError::Kg(format!("mapUid 非 JSON: {e:?}")))?;
    let PyVal::Dict(d) = obj else {
        return Err(KgError::Kg("mapUid 返回不是 dict".into()));
    };
    let data = match d.get("data") {
        Some(PyVal::Dict(x)) => x.clone(),
        _ => PyDict::new(),
    };
    let has_uid = data.get("mapUid").map(py_truthy).unwrap_or(false);
    if !has_uid {
        let code = py_str(d.get("code").unwrap_or(&PyVal::None));
        let msg = py_str(
            d.get("message")
                .filter(|v| py_truthy(v))
                .or_else(|| d.get("msg"))
                .unwrap_or(&PyVal::None),
        );
        return Err(KgError::Kg(format!(
            "拿不到 mapUid（courseId={course_id}）：{code} {msg}"
        )));
    }
    Ok(data)
}

// ── AI 学伴路（可切模型；不查课程知识库）───────────────────────────────

/// 学生端模型 value（`kg-kimi` → `"KIMI"` …）；未知名 ⇒ None。
pub fn kg_model_value(code: &str) -> Option<&'static str> {
    match code.to_ascii_lowercase().as_str() {
        "kg-kimi" | "kimi" => Some("KIMI"),
        "kg-doubao" | "doubao" => Some("豆包"),
        "kg-tongyi" | "tongyi" => Some("通义千问"),
        "kg-wenxin" | "wenxin" => Some("文心一言"),
        "kg-deepseek" | "deepseek" => Some("DeepSeek"),
        // ⚠️ 大明白 4.0 的 value 也是 DeepSeek，只有 id 能区分
        "kg-damingbai" | "damingbai" => Some("DeepSeek"),
        _ => None,
    }
}

fn assistant_headers(cfg: &UpstreamConfig) -> HeaderList {
    let origin = kg_origin();
    vec![
        ("Cookie".to_owned(), cfg.cookie.clone()),
        ("Content-Type".to_owned(), "application/json".to_owned()),
        ("accept".to_owned(), "text/event-stream".to_owned()),
        ("Origin".to_owned(), origin.clone()),
        ("Referer".to_owned(), format!("{origin}/")),
        ("User-Agent".to_owned(), USER_AGENT.to_owned()),
    ]
}

/// CASLOGC 里的**数字** userId（uuid 会让上游 400「Type mismatch」）。
pub fn assistant_uid(cfg: &UpstreamConfig) -> String {
    let raw = crate::upstream::creds::cookie_value(&cfg.cookie, "CASLOGC");
    for cand in [raw.clone(), crate::upstream::pytext::py_unquote(&raw)] {
        if let Ok(PyVal::Dict(o)) = py_loads(&cand)
            && let Some(v) = o.get("userId")
            && py_truthy(v)
        {
            return py_str(v);
        }
    }
    String::new()
}

/// 新建会话 id（GET conversationId）。⚠️ 上游是 **SSE 包装**（`data:{...}`）。
pub fn assistant_conversation(net: &mut dyn Net, cfg: &UpstreamConfig) -> Result<String, KgError> {
    let uid = assistant_uid(cfg);
    if uid.is_empty() {
        return Ok(String::new());
    }
    let url = format!(
        "{}/api/v4/ai-assistant/conversationId?userId={}",
        kg_assistant_api(),
        crate::gateway::upstreamclient::encode_uri_component(&uid)
    );
    let r = net
        .get(&url, &assistant_headers(cfg), cfg.kg_timeout)
        .map_err(|e| KgError::Kg(format!("conversationId: {e:?}")))?;
    if r.status != 200 {
        return Ok(String::new());
    }
    let parsed = crate::upstream::http::json_or_sse(Some(&r.body));
    match parsed.get("data") {
        Some(v) => Ok(py_str(v)),
        None => Ok(String::new()),
    }
}

/// `_assistant_body` 的逐字段移植（字段顺序也照抄）。
pub fn assistant_body(
    map_uid: &str,
    sc_map_uid: &str,
    question: &str,
    model_value: &str,
    course_name: &str,
    conversation_id: &str,
    uid: &str,
) -> PyDict {
    let rel = PyVal::List(vec![PyVal::Dict({
        let mut d = PyDict::new();
        d.set("course_id", PyVal::Str(sc_map_uid.to_owned()));
        d.set("map_uid", PyVal::Str(map_uid.to_owned()));
        d.set("sc_map_uid", PyVal::Str(sc_map_uid.to_owned()));
        d
    })]);
    let rel_json = py_dumps(&rel).unwrap_or_else(|_| "[]".to_owned());
    let mut di = PyDict::new();
    di.set("history_recores", PyVal::Str(String::new()));
    di.set("relation_id_list", rel.clone());
    di.set(
        "top_k",
        PyVal::Num(crate::protocol::pyjson::PyNum::new("5")),
    );
    di.set(
        "threshold",
        PyVal::Num(crate::protocol::pyjson::PyNum::new("0.95")),
    );
    let data_info = py_dumps(&PyVal::Dict(di)).unwrap_or_default();
    let mut b = PyDict::new();
    b.set("query", PyVal::Str(question.to_owned()));
    b.set("course_name", PyVal::Str(course_name.to_owned()));
    b.set("node_name", PyVal::Str(String::new()));
    b.set("kg_node_name", PyVal::Str(String::new()));
    let mut avatar = PyDict::new();
    avatar.set("courseId", PyVal::Str(sc_map_uid.to_owned()));
    avatar.set("recruitId", PyVal::Str(String::new()));
    avatar.set("chapterId", PyVal::None);
    avatar.set("videoId", PyVal::None);
    b.set("avatarRequest", PyVal::Dict(avatar));
    for k in ["recruitId", "video_url", "video_summary"] {
        b.set(k, PyVal::Str(String::new()));
    }
    b.set("node_ids", PyVal::Str("[]".to_owned()));
    b.set("video_segment", PyVal::Str("[]".to_owned()));
    b.set("data_info", PyVal::Str(data_info));
    b.set("model", PyVal::Str(model_value.to_owned()));
    b.set("intention", PyVal::Str(String::new()));
    b.set("user_id", PyVal::Str(uid.to_owned()));
    b.set("courseId", PyVal::Str(sc_map_uid.to_owned()));
    b.set("course_id", PyVal::Str(sc_map_uid.to_owned()));
    b.set("conversationId", PyVal::Str(conversation_id.to_owned()));
    b.set("isBaseCourse", PyVal::Bool(false));
    b.set("imgUrls", PyVal::List(Vec::new()));
    b.set("files", PyVal::List(Vec::new()));
    b.set("language", PyVal::Str("chinese".to_owned()));
    b.set("bizType", PyVal::Str("HOME_PAGE".to_owned()));
    b.set("scene", PyVal::Str("HOME_PAGE".to_owned()));
    b.set("is_share_course", PyVal::Bool(false));
    b.set("messageId", PyVal::Str(String::new()));
    b.set("relation_id_list", PyVal::Str(rel_json));
    b
}

/// 流式消费 AI 学伴：`event:TEXT data:{"text":…}`，`END` 停止。
#[allow(clippy::too_many_arguments)]
pub fn assistant_stream(
    net: &mut dyn Net,
    cfg: &UpstreamConfig,
    map_uid: &str,
    sc_map_uid: &str,
    question: &str,
    model_value: &str,
    course_name: &str,
    conversation_id: &str,
    on: &mut dyn FnMut(&str) -> Result<(), KgError>,
) -> Result<(), KgError> {
    let uid = assistant_uid(cfg);
    let body = assistant_body(
        map_uid,
        sc_map_uid,
        question,
        model_value,
        course_name,
        conversation_id,
        &uid,
    );
    let text = py_dumps(&PyVal::Dict(body)).unwrap_or_default();
    let url = format!(
        "{}/api/v4/ai-assistant/chatHome?userId={}",
        kg_assistant_api(),
        crate::gateway::upstreamclient::encode_uri_component(&uid)
    );
    let req = PostRequest {
        url,
        headers: assistant_headers(cfg),
        body: Some(text.into_bytes()),
        timeout: cfg.kg_timeout,
    };
    let mut start = net
        .stream_reader(&req, cfg.kg_timeout)
        .map_err(|e| KgError::Kg(format!("chatHome: {e:?}")))?;
    let mut parser = crate::upstream::sse::SseParser::new();
    loop {
        match start.reader.next_chunk() {
            Ok(Some(chunk)) => {
                parser
                    .feed(&chunk)
                    .map_err(|e| KgError::Kg(format!("chatHome SSE: {e:?}")))?;
                for (kind, t) in parser.drain() {
                    if kind == "END" {
                        return Ok(());
                    }
                    if kind == "TEXT" && !t.is_empty() {
                        on(&t)?;
                    }
                }
            }
            Ok(None) => break,
            Err(UpstreamError::Timeout(_)) => continue,
            Err(e) => return Err(KgError::Kg(format!("chatHome 读取: {e:?}"))),
        }
    }
    Ok(())
}

/// 非流式：一次性收集（探针/判据用）。
pub fn assistant_chat(
    net: &mut dyn Net,
    cfg: &UpstreamConfig,
    map_uid: &str,
    sc_map_uid: &str,
    question: &str,
    model_value: &str,
    course_name: &str,
) -> Result<(String, String), KgError> {
    let conv = assistant_conversation(net, cfg)?;
    let mut out = String::new();
    assistant_stream(
        net,
        cfg,
        map_uid,
        sc_map_uid,
        question,
        model_value,
        course_name,
        &conv,
        &mut |t| {
            out.push_str(t);
            Ok(())
        },
    )?;
    Ok((out, conv))
}

// ── Dify 路（查课程知识库；taskName 固定 kg-qa-deepseek-R1）─────────────

/// 路由：空模型 ⇒ Dify（查库）；`kg-*`/平台 value ⇒ AI 学伴（可切模型）。
pub enum KgRoute {
    Dify,
    Assistant(&'static str),
}

pub fn kg_route(model: &str) -> Result<KgRoute, String> {
    let m = model.trim();
    if m.is_empty() {
        return Ok(KgRoute::Dify);
    }
    // chat 层会把「未指定模型」补成 DEFAULT_MODEL ⇒ 这里同样当「不指定」= 查库
    if m == crate::upstream::consts::DEFAULT_MODEL {
        return Ok(KgRoute::Dify);
    }
    if let Some(v) = kg_model_value(m) {
        return Ok(KgRoute::Assistant(v));
    }
    // 也接受平台 value 本身
    match m {
        "KIMI" | "Kimi" => Ok(KgRoute::Assistant("KIMI")),
        "豆包" => Ok(KgRoute::Assistant("豆包")),
        "通义千问" => Ok(KgRoute::Assistant("通义千问")),
        "文心一言" => Ok(KgRoute::Assistant("文心一言")),
        "DeepSeek" | "deepseek" => Ok(KgRoute::Assistant("DeepSeek")),
        _ => Err(format!(
            "图谱课不支持该模型：{m}（不指定模型 = 查课程知识库；可切模型用 kg-kimi / kg-doubao / kg-tongyi / kg-wenxin / kg-deepseek / kg-damingbai）"
        )),
    }
}

/// `_kg_payload`（Dify workflow）逐字段移植。
pub fn kg_payload(
    map_uid: &str,
    sc_map_uid: &str,
    question: &str,
    conversation_id: &str,
) -> PyDict {
    let mut rel = PyDict::new();
    rel.set("map_uid", PyVal::Str(map_uid.to_owned()));
    rel.set("sc_map_uid", PyVal::Str(sc_map_uid.to_owned()));
    let mut di = PyDict::new();
    di.set("history_recores", PyVal::Str(String::new()));
    di.set("relation_id_list", PyVal::List(vec![PyVal::Dict(rel)]));
    di.set(
        "top_k",
        PyVal::Num(crate::protocol::pyjson::PyNum::new("5")),
    );
    di.set(
        "threshold",
        PyVal::Num(crate::protocol::pyjson::PyNum::new("0.95")),
    );
    let data_info = py_dumps(&PyVal::Dict(di)).unwrap_or_default();
    let mut inputs = PyDict::new();
    inputs.set("data_info", PyVal::Str(data_info));
    inputs.set("chat_id", PyVal::Str(String::new()));
    let mut b = PyDict::new();
    b.set("query", PyVal::Str(question.to_owned()));
    b.set("response_mode", PyVal::Str("streaming".to_owned()));
    b.set("taskName", PyVal::Str("kg-qa-deepseek-R1".to_owned()));
    b.set("taskType", PyVal::Str("chat-message".to_owned()));
    b.set("user_id", PyVal::Str(String::new()));
    b.set("conversation_id", PyVal::Str(conversation_id.to_owned()));
    b.set("inputs", PyVal::Dict(inputs));
    b
}

/// Dify SSE：`data: {json}`（事件在 json.event 里，没有 `event:` 行）⇒ 自己按行解析。
#[allow(clippy::too_many_arguments)]
pub fn kg_stream_dify(
    net: &mut dyn Net,
    cfg: &UpstreamConfig,
    blob_b64: &str,
    map_uid: &str,
    sc_map_uid: &str,
    question: &str,
    conversation_id: &str,
    on: &mut dyn FnMut(&str, &str) -> Result<(), KgError>,
) -> Result<String, KgError> {
    let payload = kg_payload(map_uid, sc_map_uid, question, conversation_id);
    let secret = secret_str(&PyVal::Dict(payload), blob_b64)?;
    let mut body = PyDict::new();
    body.set("secretStr", PyVal::Str(secret));
    body.set(
        "date",
        PyVal::Num(crate::protocol::pyjson::PyNum::new(now_ms().to_string())),
    );
    let text = py_dumps(&PyVal::Dict(body)).unwrap_or_default();
    let req = PostRequest {
        url: kg_dify(),
        headers: kg_headers(cfg, true),
        body: Some(text.into_bytes()),
        timeout: cfg.kg_timeout,
    };
    let mut start = net
        .stream_reader(&req, cfg.kg_timeout)
        .map_err(|e| KgError::Kg(format!("dify: {e:?}")))?;
    let mut buf: Vec<u8> = Vec::new();
    let mut conv = conversation_id.to_owned();
    loop {
        match start.reader.next_chunk() {
            Ok(Some(chunk)) => {
                buf.extend_from_slice(&chunk);
                while let Some(pos) = buf.iter().position(|b| *b == b'\n') {
                    let line: Vec<u8> = buf.drain(..=pos).collect();
                    let line = String::from_utf8_lossy(&line);
                    let line = crate::protocol::pyjson::py_strip(&line);
                    if !line.starts_with("data:") {
                        continue;
                    }
                    let tail = crate::protocol::pyjson::py_slice(line, 5, None);
                    let payload_raw = crate::protocol::pyjson::py_strip(&tail);
                    if payload_raw == "[DONE]" {
                        return Ok(conv);
                    }
                    let Ok(ev) = py_loads(payload_raw) else {
                        continue;
                    };
                    let PyVal::Dict(ev) = ev else { continue };
                    let kind = py_str(ev.get("event").unwrap_or(&PyVal::None));
                    match kind.as_str() {
                        "message" => {
                            let mut piece = py_str(ev.get("answer").unwrap_or(&PyVal::None));
                            if piece.is_empty()
                                && let Some(PyVal::Dict(data)) = ev.get("data")
                                && let Some(PyVal::Dict(outputs)) = data.get("outputs")
                                && let Some(v) = outputs.get("text")
                            {
                                piece = py_str(v);
                            }
                            if !piece.is_empty() {
                                on("answer", &piece)?;
                            }
                        }
                        "workflow_started" => {
                            let c = py_str(ev.get("conversation_id").unwrap_or(&PyVal::None));
                            if !c.is_empty() {
                                conv = c;
                            }
                        }
                        "error" => {
                            return Err(KgError::Kg(format!(
                                "图谱课上游报错：{}",
                                py_str(ev.get("message").unwrap_or(&PyVal::None))
                            )));
                        }
                        _ => {}
                    }
                }
            }
            Ok(None) => break,
            Err(UpstreamError::Timeout(_)) => continue,
            Err(e) => return Err(KgError::Kg(format!("dify 读取: {e:?}"))),
        }
    }
    Ok(conv)
}

pub fn dify_chat(
    net: &mut dyn Net,
    cfg: &UpstreamConfig,
    blob_b64: &str,
    map_uid: &str,
    sc_map_uid: &str,
    question: &str,
) -> Result<String, KgError> {
    let mut out = String::new();
    kg_stream_dify(
        net,
        cfg,
        blob_b64,
        map_uid,
        sc_map_uid,
        question,
        "",
        &mut |_kind, t| {
            out.push_str(t);
            Ok(())
        },
    )?;
    Ok(out)
}

pub fn now_ms() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}
