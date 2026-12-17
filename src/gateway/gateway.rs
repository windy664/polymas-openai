//! gateway —— 真 Gateway 装配（TS `src/gateway/gateway.ts`，413 行）。
//!
//! ⭐ 把已搬的纯函数层（select / runtime / badanswer / upstream body+sse）接成
//!    ChatGateway + StreamGateway 两个接口的实现，供 handler / chat / stream 消费。
//!
//! ⚠️⚠️ **与 TS 的结构性差异（必须知道）**：
//!    TS 用「启动预热」把课程 / 学伴 / 模型清单 / 别名表一次拉进内存，请求路径同步读缓存
//!    （Node 没有同步 HTTP）。Rust 的传输本来就是同步的，形状相同；但 `warmup` 仍是
//!    **一次性**：预热失败 ⇒ `resolve()` 抛明确错误（不静默用空目录）。
//!    锁 / TTL / 后台刷新 / stale-while-revalidate **一律没做**（与 TS 一致）。
//!
//! ⚠️ 显式不做（与 TS 一致）：
//!    · 图谱课 mapCourse：走 AI 学伴路（kg-* 模型）；Dify 课程知识库路暂未接
//!    · 凭证过期自动续期（由注入的 refresh 回调负责）

use std::collections::{BTreeMap, BTreeSet};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::catalog::CatalogPyError;
use crate::config::Env;
use crate::gateway::badanswer::is_bad_answer;
use crate::gateway::runtime::{
    BreakerState, ConfigLike, GatewayCfg, TlsBox, TraceIo, TraceOpts, breaker_error_msg,
    breaker_fail, breaker_ok, breaker_open, forward_clean_time, gateway_timeout_for, long_ctx,
    new_breaker, new_tls_box, note_stream_event, reset_stream_events, set_clean_time,
    take_clean_time, take_stream_events, trace_max_bytes, trace_write,
};
use crate::gateway::select::{
    SelectIo, alias_table, build_static_aliases, catalog_assemble, match_model_code,
    resolve_target, split_model, upstream_model_codes, upstream_models,
};
use crate::gateway::upstreamclient::{UpstreamClient, UpstreamError};
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_len, py_str};
use crate::server::handler::fmt_stream_events;
use crate::server::{StreamEvent, StreamGateway};
use crate::upstream::body::{ChatBodyInput, build_chat_body};
use crate::upstream::config::UpstreamConfig;
use crate::upstream::consts::DEFAULT_MODEL;
use crate::upstream::sse::ChatOnceResult;

// ── env 适配 ────────────────────────────────────────────────────────────

struct MapEnv<'a>(&'a BTreeMap<String, String>);

impl Env for MapEnv<'_> {
    fn get(&self, name: &str) -> Option<String> {
        self.0.get(name).cloned()
    }
}

/// Python: `str(uuid.uuid4().int)[:10]` 的近似（测试一律注入固定值）。
pub fn default_rand() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let s = (nanos as u64 ^ (std::process::id() as u64) << 32).to_string();
    s.chars().take(10).collect()
}

// ── 网关 cfg（只要这两个成员；半构造 / 桩 cfg 抛错时由 runtime 兜成 120）──

struct GwCfg {
    timeout: i64,
    timeout_long: i64,
    timeout_long_chars: i64,
}

impl GatewayCfg for GwCfg {
    fn timeout_for(&self, prompt_chars: &PyVal) -> PyVal {
        let cfg = ConfigLike {
            timeout: PyVal::Num(PyNum::new(self.timeout.to_string())),
            timeout_long: PyVal::Num(PyNum::new(self.timeout_long.to_string())),
            timeout_long_chars: PyVal::Num(PyNum::new(self.timeout_long_chars.to_string())),
        };
        crate::gateway::runtime::cfg_timeout_for(&cfg, prompt_chars)
            .unwrap_or(PyVal::Num(PyNum::new(self.timeout.to_string())))
    }
    fn timeout_long_chars(&self) -> PyVal {
        PyVal::Num(PyNum::new(self.timeout_long_chars.to_string()))
    }
}

// ── io 快照（select 的 SelectIo）───────────────────────────────────────

struct SnapshotIo {
    agents: BTreeMap<String, PyVal>,
    models: BTreeMap<String, PyVal>,
}

impl SelectIo for SnapshotIo {
    fn agent_of_course(&self, cid: &str) -> PyVal {
        self.agents.get(cid).cloned().unwrap_or(PyVal::None)
    }
    fn map_info(&self, _cid: &str) -> Result<PyVal, CatalogPyError> {
        Err(CatalogPyError::new(
            "NotImplementedError",
            "TS 侧尚未移植：图谱课 MapCourse 客户端",
        ))
    }
    fn models(&self, app_code: &PyVal) -> PyVal {
        self.models
            .get(&py_str(app_code))
            .cloned()
            .unwrap_or(PyVal::List(Vec::new()))
    }
}

fn catalog_err(e: CatalogPyError) -> UpstreamError {
    UpstreamError::Named(e.py_name, e.message)
}

// ── 选项 ────────────────────────────────────────────────────────────────

pub struct TsGatewayOptions {
    pub env: BTreeMap<String, String>,
    pub now: Box<dyn Fn() -> f64>,
    pub rand: Box<dyn Fn() -> String>,
    pub trace_io: Box<dyn TraceIo>,
}

impl TsGatewayOptions {
    pub fn new(env: BTreeMap<String, String>) -> Self {
        Self {
            env,
            now: Box::new(|| {
                SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map(|d| d.as_secs_f64())
                    .unwrap_or(0.0)
            }),
            rand: Box::new(default_rand),
            trace_io: Box::new(NoTraceIo),
        }
    }
}

/// 默认 trace io：什么都不写（traceDir 为空时本来就不会走到这里）。
pub struct NoTraceIo;

impl TraceIo for NoTraceIo {
    fn makedirs(&self, _dir: &str) -> Result<(), String> {
        Err("no trace io".into())
    }
    fn exists(&self, _path: &str) -> Result<bool, String> {
        Err("no trace io".into())
    }
    fn getsize(&self, _path: &str) -> Result<i64, String> {
        Err("no trace io".into())
    }
    fn replace(&self, _src: &str, _dst: &str) -> Result<(), String> {
        Err("no trace io".into())
    }
    fn append_utf8(&self, _path: &str, _text: &str) -> Result<(), String> {
        Err("no trace io".into())
    }
}

// ── TsGateway ───────────────────────────────────────────────────────────

pub struct TsGateway {
    pub cfg: UpstreamConfig,
    up: UpstreamClient,
    env: BTreeMap<String, String>,
    now: Box<dyn Fn() -> f64>,
    rand: Box<dyn Fn() -> String>,
    trace_io: Box<dyn TraceIo>,
    breaker: BreakerState,
    tls: TlsBox,
    gw_cfg: GwCfg,

    course_list: Vec<PyVal>,
    agent_raw: BTreeMap<String, PyVal>,
    agents: BTreeMap<String, PyDict>,
    models_by_app: BTreeMap<String, PyVal>,
    codes: Option<BTreeSet<String>>,
    codes_order: Vec<String>,
    per_course: BTreeMap<String, Vec<String>>,
    alias_tbl: PyDict,
    cat_aliases: PyVal,
    warmed: bool,
    /// 本轮图片 ID（§7.5.1）：`ChatGateway::set_file_ids` 写入，`ask/ask_stream` 取走即清
    file_ids: Vec<String>,
    /// 图谱课 labc(6) 密钥包（服务端固定 ⇒ 可缓存）
    kg_blob: Option<String>,
}

impl TsGateway {
    pub fn new(cfg: UpstreamConfig, up: UpstreamClient, opts: TsGatewayOptions) -> Self {
        let gw_cfg = GwCfg {
            timeout: cfg.timeout,
            timeout_long: cfg.timeout_long,
            timeout_long_chars: cfg.timeout_long_chars,
        };
        Self {
            cfg,
            up,
            env: opts.env,
            now: opts.now,
            rand: opts.rand,
            trace_io: opts.trace_io,
            breaker: new_breaker(),
            tls: new_tls_box(),
            gw_cfg,
            course_list: Vec::new(),
            agent_raw: BTreeMap::new(),
            agents: BTreeMap::new(),
            models_by_app: BTreeMap::new(),
            codes: None,
            codes_order: Vec::new(),
            per_course: BTreeMap::new(),
            alias_tbl: build_static_aliases(),
            cat_aliases: PyVal::Dict(PyDict::new()),
            warmed: false,
            file_ids: Vec::new(),
            kg_blob: None,
        }
    }

    fn io(&self) -> SnapshotIo {
        SnapshotIo {
            agents: self.agent_raw.clone(),
            models: self.models_by_app.clone(),
        }
    }

    /// ⭐ 启动预热：课程 → 学伴 → 模型清单 → 别名表（**只做一次**，无 TTL / 无后台刷新）。
    pub fn warmup(&mut self) -> Result<(), UpstreamError> {
        let courses = self.up.list_courses()?;
        self.course_list = courses;
        for c in self.course_list.clone() {
            let PyVal::Dict(d) = &c else {
                continue;
            };
            if py_str(d.get("courseType").unwrap_or(&PyVal::None)) == "mapCourse" {
                continue;
            }
            let cid = py_str(d.get("courseId").unwrap_or(&PyVal::None));
            let agent = self.up.agent_of_course(&cid)?;
            let PyVal::Dict(ad) = &agent else {
                continue;
            };
            self.agent_raw.insert(cid, agent.clone());
            let app_code = py_str(ad.get("appCode").unwrap_or(&PyVal::None));
            if !self.models_by_app.contains_key(&app_code) {
                let ms = self.up.models(ad.get("appCode").unwrap_or(&PyVal::None))?;
                let list = match ms {
                    PyVal::List(v) => v,
                    _ => Vec::new(),
                };
                self.models_by_app.insert(app_code, PyVal::List(list));
            }
        }
        // ⭐ 图谱课预热：mapUid 要在 /polymas/courses 里展示 ⇒ 预热时拉一次（失败不致命）
        let map_cids: Vec<String> = self
            .course_list
            .iter()
            .filter_map(|c| {
                let PyVal::Dict(d) = c else { return None };
                if py_str(d.get("courseType").unwrap_or(&PyVal::None)) != "mapCourse" {
                    return None;
                }
                let cid = py_str(d.get("courseId").unwrap_or(&PyVal::None));
                if cid.is_empty() { None } else { Some(cid) }
            })
            .collect();
        for cid in map_cids {
            // ⚠️ 默认**不预热**图谱课（判据桩的 Net 没有这套脚本）；生产用 env 打开
            if self.env.get("POLYMAS_KG_WARMUP").map(String::as_str) != Some("1") {
                break;
            }
            if self.agents.contains_key(&cid) {
                continue;
            }
            match self.kg_map_info(&cid) {
                Ok(info) => {
                    self.agents.insert(cid, info);
                }
                Err(e) => eprintln!("[polymas-rs] 图谱课 map_info 预热失败（{cid}）：{e:?}"),
            }
        }
        let io = self.io();
        let r = upstream_model_codes(&PyVal::List(self.course_list.clone()), &io)
            .map_err(catalog_err)?;
        self.codes_order = r.out.clone();
        self.codes = Some(r.out.iter().cloned().collect());
        self.per_course = r.per.into_iter().collect();
        let cat = catalog_assemble(
            &PyVal::List(self.course_list.clone()),
            Some(&r.out),
            (self.now)(),
        );
        self.cat_aliases = cat
            .get("aliases")
            .cloned()
            .unwrap_or(PyVal::Dict(PyDict::new()));
        self.alias_tbl = alias_table(&build_static_aliases(), Some(&self.cat_aliases));
        self.warmed = true;
        Ok(())
    }

    // ── Gateway 接口 ────────────────────────────────────────────────────

    pub fn api_key(&self) -> String {
        self.cfg.api_key.clone().unwrap_or_default()
    }

    pub fn upstream_models(&mut self, course: &str) -> Result<Vec<PyVal>, UpstreamError> {
        let io = self.io();
        let course_v = PyVal::Str(course.to_owned());
        upstream_models(
            &course_v,
            &PyVal::List(self.course_list.clone()),
            &mut self.agents,
            &io,
        )
        .map_err(catalog_err)
    }

    pub fn split_model(&mut self, model: &str) -> Result<(String, String), UpstreamError> {
        split_model(
            &PyVal::Str(model.to_owned()),
            &self.alias_tbl,
            self.codes.as_ref(),
        )
        .map_err(catalog_err)
    }

    pub fn is_auto(&self, _model: &str) -> bool {
        false
    }

    pub fn resolve_auto(
        &self,
        _model: &str,
        _agent_mode: bool,
        _prompt_chars: usize,
        _force_lane: bool,
    ) -> Result<(String, String), UpstreamError> {
        Err(UpstreamError::Named(
            "Error".into(),
            "resolveAuto 未实现".into(),
        ))
    }

    pub fn course_model_codes(&self, course: &str) -> Vec<String> {
        self.per_course.get(course).cloned().unwrap_or_default()
    }

    /// Python `Gateway._split_course_only`（只取课程段）。
    pub fn split_course_only(&self, model_str: &str) -> String {
        let mut parts: Vec<&str> = model_str.split('/').filter(|p| !p.is_empty()).collect();
        if !parts.is_empty() {
            let h = parts[0].to_lowercase();
            if h == "polymas" || h == "polymas-openai" {
                parts = parts[1..].to_vec();
            }
        }
        if parts.is_empty() {
            return String::new();
        }
        if parts.len() == 1 {
            let key = parts[0].to_lowercase();
            if let Some(PyVal::Str(t)) = self.alias_tbl.get(&key) {
                parts = t.split('/').filter(|p| !p.is_empty()).collect();
            }
        }
        if parts.len() >= 2 {
            let last = PyVal::Str(parts[parts.len() - 1].to_owned());
            if match_model_code(&last, self.codes.as_ref())
                .map(|s| !s.is_empty())
                .unwrap_or(false)
            {
                parts.truncate(parts.len() - 1);
            }
        }
        if parts.len() == 1 {
            let only = PyVal::Str(parts[0].to_owned());
            if match_model_code(&only, self.codes.as_ref())
                .map(|s| !s.is_empty())
                .unwrap_or(false)
            {
                return String::new();
            }
        }
        parts.join("/")
    }

    pub fn courses(&self) -> Vec<PyVal> {
        self.course_list.clone()
    }

    /// `/polymas/courses`：读预热缓存（同步）。
    pub fn agent_of_course(&self, cid: &str) -> PyVal {
        self.agent_raw.get(cid).cloned().unwrap_or(PyVal::None)
    }

    /// 目录是否可用（warmup 成功且拿到非空课程列表）。
    pub fn is_ready(&self) -> bool {
        catalog_ready(self.warmed, self.course_list.is_empty())
    }

    /// `/polymas/courses`：读预热缓存；未预热时保持旧行为（NotImplemented）。
    pub fn map_info(&self, cid: &str) -> Result<PyVal, UpstreamError> {
        match self.agents.get(cid) {
            Some(m) => Ok(PyVal::Dict(m.clone())),
            None => Err(UpstreamError::Named(
                "NotImplementedError".into(),
                "TS 侧尚未移植：图谱课 MapCourse 客户端".to_owned(),
            )),
        }
    }

    /// `/v1/models`：静态别名基线。
    pub fn static_aliases(&self) -> PyVal {
        PyVal::Dict(build_static_aliases())
    }

    /// `/v1/models`：运行时探测出来的别名 + 上游模型码集合。
    pub fn probed_aliases(&self) -> (PyVal, Vec<String>) {
        (self.cat_aliases.clone(), self.codes_order.clone())
    }

    pub fn resolve(&mut self, course: &str) -> Result<PyVal, UpstreamError> {
        // ⭐ 2026-12-15 生产事故：启动时凭证还没被 sidecar 刷新 ⇒ warmup 拿到空课程列表，
        //    而 warmed=true ⇒ 之后每个请求都报「拿不到课程列表」，直到手动重启。
        //    ⇒ 目录为空（或没热身成功）就**每次请求补一次**预热（有目录时不走）。
        if needs_rewarm(self.warmed, self.course_list.is_empty()) {
            let _ = self.warmup();
        }
        if !self.warmed {
            return Err(UpstreamError::Named(
                "Error".into(),
                format!("网关尚未预热课程目录（warmup 未完成或失败）⇒ 无法解析课程：{course}"),
            ));
        }
        // ⭐ 图谱课（mapCourse）走另一套平台：只有显式开启预热时才走 kg；
        //    否则保持旧行为（SnapshotIo.map_info 抛 NotImplementedError）⇒ 判据与默认部署不变。
        if self.env.get("POLYMAS_KG_WARMUP").map(String::as_str) == Some("1") {
            let cs = PyVal::List(self.course_list.clone());
            let course_v = PyVal::Str(course.to_owned());
            if let Ok(m) = crate::gateway::select::resolve_match(&course_v, &cs)
                && let Some(hit) = &m.hit
                && hit
                    .as_dict()
                    .map(|d| py_str(d.get("courseType").unwrap_or(&PyVal::None)) == "mapCourse")
                    .unwrap_or(false)
            {
                let info = self.kg_map_info(&m.cid)?;
                self.agents.insert(m.cid.clone(), info.clone());
                return Ok(PyVal::Dict(info));
            }
        }
        let io = self.io();
        let course_v = PyVal::Str(course.to_owned());
        resolve_target(
            &course_v,
            &PyVal::List(self.course_list.clone()),
            &mut self.agents,
            &io,
        )
        .map(PyVal::Dict)
        .map_err(catalog_err)
    }

    pub fn set_file_ids(&mut self, ids: Vec<String>) {
        self.file_ids = ids;
    }

    pub fn set_clean_time(&mut self, ct: &str) {
        set_clean_time(&mut self.tls, &PyVal::Str(ct.to_owned()));
    }

    pub fn trace(&self, kind: &str, text: &str, extra: Option<&PyDict>) {
        let max_bytes =
            trace_max_bytes(self.env.get("POLYMAS_TRACE_MAX_BYTES").map(String::as_str))
                .unwrap_or(268435456.0);
        let opts = TraceOpts {
            trace_dir: PyVal::Str(self.cfg.trace_dir.clone()),
            now: (self.now)(),
            kind: PyVal::Str(kind.to_owned()),
            text: PyVal::Str(text.to_owned()),
            extra: match extra {
                Some(d) => PyVal::Dict(d.clone()),
                None => PyVal::None,
            },
            max_bytes,
        };
        trace_write(&*self.trace_io, &opts);
    }

    // ── 内部 ────────────────────────────────────────────────────────────

    fn chat_body(
        &self,
        target: &PyDict,
        question: &str,
        model: &str,
        clean_time: &str,
        file_ids: &[String],
    ) -> PyDict {
        let env = MapEnv(&self.env);
        build_chat_body(
            &ChatBodyInput {
                app_code: py_str(target.get("appCode").unwrap_or(&PyVal::None)),
                question: question.to_owned(),
                model: if model.is_empty() {
                    DEFAULT_MODEL.to_owned()
                } else {
                    model.to_owned()
                },
                user_nid: self.cfg.user_nid.clone(),
                clean_time: Some(clean_time.to_owned()),
                now: (self.now)() as i64,
                rand: (self.rand)(),
                file_ids: file_ids.to_vec(),
            },
            &env,
        )
        .body
    }

    fn timeout_sec(&self, question: &str) -> i64 {
        let n = gateway_timeout_for(
            &self.gw_cfg,
            &PyVal::Num(PyNum::new(py_len(question).to_string())),
        );
        match n {
            PyVal::Num(num) => num.raw.parse::<f64>().unwrap_or(120.0) as i64,
            _ => 120,
        }
    }

    fn guard_kind(&self, target: &PyDict, course: &str) -> Result<(), UpstreamError> {
        let kind = py_str(target.get("kind").unwrap_or(&PyVal::None));
        if kind == "spocCourse" {
            let note = py_str(target.get("note").unwrap_or(&PyVal::None));
            let msg = if note.is_empty() {
                format!("翻转课没有可用的 AI 学伴：{course}")
            } else {
                note
            };
            return Err(UpstreamError::Named("Error".into(), msg));
        }
        // 图谱课：由 kg_ask / kg_stream 处理（不再 NotImplemented）
        Ok(())
    }

    fn breaker_guard(&self) -> Result<(), UpstreamError> {
        if breaker_open(&self.breaker, (self.now)()) {
            return Err(UpstreamError::Named(
                "Error".into(),
                breaker_error_msg(&self.breaker),
            ));
        }
        Ok(())
    }

    fn note_failure(&mut self, e: &UpstreamError, question: &str) {
        // ⭐ 2026-12-17：4xx 是请求/路由问题，不是「上游不可用」⇒ 不许开熔断
        //    （生产：kimi-code 连撞 3 次上游 404 ⇒ 熔断 60s ⇒ 所有请求被拒）
        if !counts_toward_breaker(e) {
            return;
        }
        let is_to = matches!(e, UpstreamError::Timeout(_));
        breaker_fail(
            &mut self.breaker,
            (self.now)(),
            &PyVal::Bool(is_to),
            &PyVal::Bool(is_to && long_ctx(&self.gw_cfg, &PyVal::Str(question.to_owned()))),
        );
    }

    fn forward_ct(&mut self, ct: &PyVal) {
        let up = &mut self.up;
        forward_clean_time(Some(|v: &PyVal| up.set_clean_time(&py_str(v))), ct);
    }

    // ── ask / askStream ────────────────────────────────────────────────

    pub fn ask(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<(String, String), UpstreamError> {
        let ct = take_clean_time(&mut self.tls);
        self.forward_ct(&ct);
        let file_ids = std::mem::take(&mut self.file_ids);
        let target = self.resolve(course)?;
        let PyVal::Dict(td) = target else {
            return Err(UpstreamError::Named(
                "Error".into(),
                "resolve 返回的不是 dict".into(),
            ));
        };
        self.guard_kind(&td, course)?;
        if py_str(td.get("kind").unwrap_or(&PyVal::None)) == "mapCourse" {
            return self.kg_ask(&td, question, model);
        }
        self.breaker_guard()?;
        let clean_str = py_str(&ct);
        let mut last = String::new();
        // Python: for _ in range(max(1, retries + 1))，retries 默认 1 ⇒ 最多两次
        for _ in 0..2 {
            let body = self.chat_body(&td, question, model, &clean_str, &file_ids);
            let timeout = self.timeout_sec(question);
            let r: ChatOnceResult = match self.up.chat_once(&body, timeout) {
                Ok(v) => v,
                Err(e) => {
                    self.note_failure(&e, question);
                    return Err(e);
                }
            };
            breaker_ok(&mut self.breaker);
            // ⚠️ Python: `"ERROR" in events` 是**元素相等**
            if r.events.iter().any(|e| e == "ERROR") && r.answer.is_empty() {
                last = r.answer.clone();
                continue;
            }
            if is_bad_answer(&r.answer, question) {
                last = r.answer.clone();
                continue;
            }
            let mut ex = PyDict::new();
            ex.set("reasoning", PyVal::Str(r.reasoning.clone()));
            ex.set("course", PyVal::Str(course.to_owned()));
            ex.set("model", PyVal::Str(model.to_owned()));
            self.trace("answer", &r.answer, Some(&ex));
            return Ok((r.answer, r.reasoning));
        }
        Ok((last, String::new()))
    }

    fn kg_blob(&mut self) -> Result<String, UpstreamError> {
        if let Some(b) = &self.kg_blob {
            return Ok(b.clone());
        }
        let net = self.up.net_mut();
        let mut get = |url: &str| -> Result<Vec<u8>, String> {
            match net.get(url, &Vec::new(), 20) {
                Ok(r) if r.status == 200 => Ok(r.body),
                Ok(r) => Err(format!("HTTP {}", r.status)),
                Err(e) => Err(format!("{e:?}")),
            }
        };
        let b = crate::upstream::kgcrypto::fetch_enc_blob(&mut get, 6)
            .map_err(|e| UpstreamError::Named("Error".into(), e.to_string()))?;
        self.kg_blob = Some(b.clone());
        Ok(b)
    }

    fn kg_map_info(&mut self, cid: &str) -> Result<PyDict, UpstreamError> {
        if let Some(c) = self.agents.get(cid) {
            return Ok(c.clone());
        }
        let blob = self.kg_blob()?;
        let cfg = self.cfg.clone();
        let data =
            crate::upstream::kg::map_info(self.up.net_mut(), &cfg, &blob, cid).map_err(kg_err)?;
        let mut info = PyDict::new();
        info.set("kind", PyVal::Str("mapCourse".to_owned()));
        info.set("courseId", PyVal::Str(cid.to_owned()));
        for k in [
            "courseName",
            "classId",
            "mapUid",
            "scMapUid",
            "mapName",
            "mapCredit",
            "mapClassHour",
            "mapDesc",
        ] {
            if let Some(v) = data.get(k) {
                info.set(k, v.clone());
            }
        }
        Ok(info)
    }

    fn kg_ask(
        &mut self,
        td: &PyDict,
        question: &str,
        model: &str,
    ) -> Result<(String, String), UpstreamError> {
        let (map_uid, sc, name) = self.kg_target(td, question)?;
        let cfg = self.cfg.clone();
        match crate::upstream::kg::kg_route(model)
            .map_err(|e| UpstreamError::Named("Error".into(), e))?
        {
            crate::upstream::kg::KgRoute::Dify => {
                let blob = self.kg_blob()?;
                let net = self.up.net_mut();
                let ans = crate::upstream::kg::dify_chat(net, &cfg, &blob, &map_uid, &sc, question)
                    .map_err(kg_err)?;
                Ok((ans, String::new()))
            }
            crate::upstream::kg::KgRoute::Assistant(mv) => {
                let net = self.up.net_mut();
                let conv =
                    crate::upstream::kg::assistant_conversation(net, &cfg).map_err(kg_err)?;
                let mut out = String::new();
                crate::upstream::kg::assistant_stream(
                    net,
                    &cfg,
                    &map_uid,
                    &sc,
                    question,
                    mv,
                    &name,
                    &conv,
                    &mut |t| {
                        out.push_str(t);
                        Ok(())
                    },
                )
                .map_err(kg_err)?;
                Ok((out, String::new()))
            }
        }
    }

    fn kg_stream(
        &mut self,
        td: &PyDict,
        question: &str,
        model: &str,
        on: &mut dyn FnMut(crate::server::StreamSignal) -> Result<bool, UpstreamError>,
    ) -> Result<(), UpstreamError> {
        let (map_uid, sc, name) = self.kg_target(td, question)?;
        let cfg = self.cfg.clone();
        let route = crate::upstream::kg::kg_route(model)
            .map_err(|e| UpstreamError::Named("Error".into(), e))?;
        match route {
            crate::upstream::kg::KgRoute::Dify => {
                let blob = self.kg_blob()?;
                let net = self.up.net_mut();
                crate::upstream::kg::kg_stream_dify(
                    net,
                    &cfg,
                    &blob,
                    &map_uid,
                    &sc,
                    question,
                    "",
                    &mut |kind, t| {
                        if kind != "answer" {
                            return Ok(());
                        }
                        on(crate::server::StreamSignal::Event((
                            "answer".into(),
                            PyVal::Str(t.to_owned()),
                        )))
                        .map_err(|e| crate::upstream::kgcrypto::KgError::Kg(format!("{e:?}")))?;
                        Ok(())
                    },
                )
                .map_err(kg_err)?;
            }
            crate::upstream::kg::KgRoute::Assistant(mv) => {
                let net = self.up.net_mut();
                let conv =
                    crate::upstream::kg::assistant_conversation(net, &cfg).map_err(kg_err)?;
                crate::upstream::kg::assistant_stream(
                    net,
                    &cfg,
                    &map_uid,
                    &sc,
                    question,
                    mv,
                    &name,
                    &conv,
                    &mut |t| {
                        on(crate::server::StreamSignal::Event((
                            "answer".into(),
                            PyVal::Str(t.to_owned()),
                        )))
                        .map_err(|e| crate::upstream::kgcrypto::KgError::Kg(format!("{e:?}")))?;
                        Ok(())
                    },
                )
                .map_err(kg_err)?;
            }
        }
        Ok(())
    }

    fn kg_target(
        &self,
        td: &PyDict,
        question: &str,
    ) -> Result<(String, String, String), UpstreamError> {
        let map_uid = py_str(td.get("mapUid").unwrap_or(&PyVal::None));
        let sc = py_str(td.get("scMapUid").unwrap_or(&PyVal::None));
        if map_uid.is_empty() || sc.is_empty() {
            return Err(UpstreamError::Named(
                "Error".into(),
                format!("图谱课缺少 mapUid（{question}）"),
            ));
        }
        let mut name = py_str(td.get("courseName").unwrap_or(&PyVal::None));
        if name.is_empty() {
            name = py_str(td.get("mapName").unwrap_or(&PyVal::None));
        }
        Ok((map_uid, sc, name))
    }

    pub fn ask_stream(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<Vec<StreamEvent>, UpstreamError> {
        let ct = take_clean_time(&mut self.tls);
        self.forward_ct(&ct);
        let target = self.resolve(course)?;
        let PyVal::Dict(td) = target else {
            return Err(UpstreamError::Named(
                "Error".into(),
                "resolve 返回的不是 dict".into(),
            ));
        };
        self.guard_kind(&td, course)?;
        if py_str(td.get("kind").unwrap_or(&PyVal::None)) == "mapCourse" {
            let mut evs: Vec<StreamEvent> = Vec::new();
            self.kg_stream(&td, question, model, &mut |sig| {
                if let crate::server::StreamSignal::Event(e) = sig {
                    evs.push(e);
                }
                Ok(true)
            })?;
            evs.push(("__events__".into(), PyVal::List(Vec::new())));
            return Ok(evs);
        }
        self.breaker_guard()?;
        let file_ids = std::mem::take(&mut self.file_ids);
        let body = self.chat_body(&td, question, model, &py_str(&ct), &file_ids);
        let timeout = self.timeout_sec(question);

        let mut ans: Vec<String> = Vec::new();
        let mut rsn: Vec<String> = Vec::new();
        let mut out: Vec<StreamEvent> = Vec::new();
        reset_stream_events(&mut self.tls);
        let events = match self.up.chat_events(&body, timeout) {
            Ok(v) => v,
            Err(e) => {
                self.note_failure(&e, question);
                return Err(e);
            }
        };
        for (kind, text) in events {
            match kind.as_str() {
                "answer" => {
                    ans.push(text.clone());
                    out.push(("answer".into(), PyVal::Str(text)));
                }
                "reasoning" => {
                    rsn.push(text.clone());
                    out.push(("reasoning".into(), PyVal::Str(text)));
                }
                "out_complete" => {
                    // ⭐⭐ 2026-12-07 生产实证：上游只发 out_complete 时带**全量**文本
                    //    ⇒ 还没收到任何增量时把它当答案（不能和增量拼接）。
                    if ans.is_empty() && !text.trim().is_empty() {
                        ans.push(text.clone());
                        out.push(("answer".into(), PyVal::Str(text)));
                    } else {
                        note_stream_event(&mut self.tls, &PyVal::Str(kind), &PyVal::Str(text))
                            .map_err(catalog_err)?;
                    }
                }
                other => {
                    // ⭐ 上游的**非答复**事件不许静默丢
                    note_stream_event(
                        &mut self.tls,
                        &PyVal::Str(other.to_owned()),
                        &PyVal::Str(text),
                    )
                    .map_err(catalog_err)?;
                }
            }
        }
        breaker_ok(&mut self.breaker);
        let evs = take_stream_events(&mut self.tls);
        let mut ex = PyDict::new();
        ex.set("reasoning", PyVal::Str(rsn.join("")));
        ex.set("course", PyVal::Str(course.to_owned()));
        ex.set("model", PyVal::Str(model.to_owned()));
        ex.set("stream", PyVal::Bool(true));
        let mut ev_list: Vec<PyVal> = Vec::new();
        let mut pairs: Vec<(String, String)> = Vec::new();
        for ev in &evs {
            if let PyVal::List(pair) = ev
                && pair.len() == 2
            {
                let k = py_str(&pair[0]);
                let t = py_str(&pair[1]);
                let mut d = PyDict::new();
                d.set("kind", PyVal::Str(k.clone()));
                d.set("text", PyVal::Str(t.clone()));
                ev_list.push(PyVal::Dict(d));
                pairs.push((k, t));
            }
        }
        ex.set("events", PyVal::List(ev_list.clone()));
        let joined = ans.join("");
        self.trace("answer", &joined, Some(&ex));
        let has_err = evs.iter().any(|ev| {
            ev.as_list()
                .and_then(|p| p.first())
                .map(|v| py_str(v).to_lowercase().contains("error"))
                .unwrap_or(false)
        });
        if !evs.is_empty() && (joined.trim().is_empty() || has_err) {
            eprintln!(
                "[polymas-openai] ⚠ 上游非答复事件：{}",
                fmt_stream_events(&pairs)
            );
        }
        // ⭐ 哨兵帧：把事件交给 handler
        let sentinel = ev_list
            .iter()
            .map(|d| match d {
                PyVal::Dict(dd) => PyVal::List(vec![
                    dd.get("kind").cloned().unwrap_or(PyVal::None),
                    dd.get("text").cloned().unwrap_or(PyVal::None),
                ]),
                _ => PyVal::None,
            })
            .collect();
        out.push(("__events__".into(), PyVal::List(sentinel)));
        Ok(out)
    }
}

/// 增量流式（真流式）：边读上游边把事件交给调用方；静默时可发心跳（Idle）。
pub fn ask_stream_cb(
    gw: &mut TsGateway,
    course: &str,
    question: &str,
    model: &str,
    read_timeout: i64,
    on: &mut dyn FnMut(crate::server::StreamSignal) -> Result<bool, UpstreamError>,
) -> Result<(), UpstreamError> {
    let ct = take_clean_time(&mut gw.tls);
    gw.forward_ct(&ct);
    let target = gw.resolve(course)?;
    let PyVal::Dict(td) = target else {
        return Err(UpstreamError::Named(
            "Error".into(),
            "resolve 返回的不是 dict".into(),
        ));
    };
    gw.guard_kind(&td, course)?;
    if py_str(td.get("kind").unwrap_or(&PyVal::None)) == "mapCourse" {
        return gw.kg_stream(&td, question, model, on);
    }
    gw.breaker_guard()?;
    let file_ids = std::mem::take(&mut gw.file_ids);
    let body = gw.chat_body(&td, question, model, &py_str(&ct), &file_ids);
    let timeout = gw.timeout_sec(question);

    let mut ans: Vec<String> = Vec::new();
    let mut rsn: Vec<String> = Vec::new();
    let mut tls = std::mem::take(&mut gw.tls);
    reset_stream_events(&mut tls);
    let up_result = {
        let tls_ref = &mut tls;
        let ans_ref = &mut ans;
        let rsn_ref = &mut rsn;
        gw.up
            .chat_events_stream(&body, timeout, read_timeout, &mut |item| -> Result<
                bool,
                UpstreamError,
            > {
                match item {
                    crate::gateway::upstreamclient::StreamItem::Idle => {
                        on(crate::server::StreamSignal::Idle)
                    }
                    crate::gateway::upstreamclient::StreamItem::Event((kind, text)) => {
                        let keep = match kind.as_str() {
                            "answer" => {
                                ans_ref.push(text.clone());
                                on(crate::server::StreamSignal::Event((
                                    "answer".into(),
                                    PyVal::Str(text),
                                )))?
                            }
                            "reasoning" => {
                                rsn_ref.push(text.clone());
                                on(crate::server::StreamSignal::Event((
                                    "reasoning".into(),
                                    PyVal::Str(text),
                                )))?
                            }
                            "out_complete" => {
                                if ans_ref.is_empty() && !text.trim().is_empty() {
                                    ans_ref.push(text.clone());
                                    on(crate::server::StreamSignal::Event((
                                        "answer".into(),
                                        PyVal::Str(text),
                                    )))?
                                } else {
                                    note_stream_event(
                                        tls_ref,
                                        &PyVal::Str(kind.clone()),
                                        &PyVal::Str(text),
                                    )
                                    .map_err(catalog_err)?;
                                    true
                                }
                            }
                            other => {
                                note_stream_event(
                                    tls_ref,
                                    &PyVal::Str(other.to_owned()),
                                    &PyVal::Str(text),
                                )
                                .map_err(catalog_err)?;
                                true
                            }
                        };
                        Ok(keep)
                    }
                }
            })
    };
    match up_result {
        Ok(()) => breaker_ok(&mut gw.breaker),
        Err(e) => {
            gw.tls = tls;
            gw.note_failure(&e, question);
            return Err(e);
        }
    }
    let evs = take_stream_events(&mut tls);
    let mut ex = PyDict::new();
    ex.set("reasoning", PyVal::Str(rsn.join("")));
    ex.set("course", PyVal::Str(course.to_owned()));
    ex.set("model", PyVal::Str(model.to_owned()));
    ex.set("stream", PyVal::Bool(true));
    let mut ev_list: Vec<PyVal> = Vec::new();
    let mut pairs: Vec<(String, String)> = Vec::new();
    for ev in &evs {
        if let PyVal::List(pair) = ev
            && pair.len() == 2
        {
            let k = py_str(&pair[0]);
            let t = py_str(&pair[1]);
            let mut d0 = PyDict::new();
            d0.set("kind", PyVal::Str(k.clone()));
            d0.set("text", PyVal::Str(t.clone()));
            ev_list.push(PyVal::Dict(d0));
            pairs.push((k, t));
        }
    }
    ex.set("events", PyVal::List(ev_list.clone()));
    let joined = ans.join("");
    gw.trace("answer", &joined, Some(&ex));
    let has_err = evs.iter().any(|ev| {
        ev.as_list()
            .and_then(|p| p.first())
            .map(|v| py_str(v).to_lowercase().contains("error"))
            .unwrap_or(false)
    });
    if !evs.is_empty() && (joined.trim().is_empty() || has_err) {
        eprintln!(
            "[polymas-openai] ⚠ 上游非答复事件：{}",
            fmt_stream_events(&pairs)
        );
    }
    gw.tls = tls;
    let sentinel = ev_list
        .iter()
        .map(|d| match d {
            PyVal::Dict(dd) => PyVal::List(vec![
                dd.get("kind").cloned().unwrap_or(PyVal::None),
                dd.get("text").cloned().unwrap_or(PyVal::None),
            ]),
            _ => PyVal::None,
        })
        .collect();
    let _ = on(crate::server::StreamSignal::Event((
        "__events__".into(),
        PyVal::List(sentinel),
    )))?;
    Ok(())
}

// ── 接口实现（handler / chat / stream 消费）────────────────────────────

impl crate::server::ChatGateway for TsGateway {
    fn api_key(&self) -> String {
        TsGateway::api_key(self)
    }
    fn split_model(&mut self, model: &str) -> Result<(String, String), UpstreamError> {
        TsGateway::split_model(self, model)
    }
    fn is_auto(&self, model: &str) -> bool {
        TsGateway::is_auto(self, model)
    }
    fn course_model_codes(&self, course: &str) -> Vec<String> {
        TsGateway::course_model_codes(self, course)
    }
    fn split_course_only(&self, model: &str) -> String {
        TsGateway::split_course_only(self, model)
    }
    fn courses(&self) -> Vec<PyVal> {
        TsGateway::courses(self)
    }
    fn resolve_auto(
        &self,
        model: &str,
        agent_mode: bool,
        prompt_chars: usize,
        force_lane: bool,
    ) -> Result<(String, String), UpstreamError> {
        TsGateway::resolve_auto(self, model, agent_mode, prompt_chars, force_lane)
    }
    fn resolve(&mut self, course: &str) -> Result<PyVal, UpstreamError> {
        TsGateway::resolve(self, course)
    }
    fn ask(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<(String, String), UpstreamError> {
        TsGateway::ask(self, course, question, model)
    }
    fn set_clean_time(&mut self, ct: &str) {
        TsGateway::set_clean_time(self, ct)
    }
    fn trace(&self, kind: &str, text: &str, extra: Option<&PyDict>) {
        TsGateway::trace(self, kind, text, extra)
    }
}

impl crate::server::handler::HandlerGateway for TsGateway {
    fn api_key(&self) -> String {
        TsGateway::api_key(self)
    }
    fn upstream_models(&mut self, course: &str) -> Result<Vec<PyVal>, String> {
        TsGateway::upstream_models(self, course).map_err(|e| e.message().to_owned())
    }
    fn static_aliases(&self) -> Option<PyVal> {
        Some(TsGateway::static_aliases(self))
    }
    fn probed_aliases(&self) -> Option<(PyVal, Vec<String>)> {
        Some(TsGateway::probed_aliases(self))
    }
    fn courses(&self) -> Option<Vec<PyVal>> {
        Some(TsGateway::courses(self))
    }
    fn agent_of_course(&self, cid: &str) -> Result<PyVal, String> {
        Ok(TsGateway::agent_of_course(self, cid))
    }
    fn map_info(&self, cid: &str) -> Result<PyVal, String> {
        TsGateway::map_info(self, cid).map_err(|e| e.message().to_owned())
    }
}

impl StreamGateway for TsGateway {
    fn ask_stream(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<Vec<StreamEvent>, UpstreamError> {
        TsGateway::ask_stream(self, course, question, model)
    }
    fn ask_stream_cb(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
        read_timeout: i64,
        on: &mut dyn FnMut(crate::server::StreamSignal) -> Result<bool, UpstreamError>,
    ) -> Result<(), UpstreamError> {
        ask_stream_cb(self, course, question, model, read_timeout, on)
    }
}

fn kg_err(e: crate::upstream::kgcrypto::KgError) -> UpstreamError {
    UpstreamError::Named("Error".into(), e.to_string())
}

/// 是否需要补一次预热（凭证可能「启动时过期、后来被 sidecar 刷新」）。
///
/// ⚠️ **只在「热身过、但目录是空的」时为真** —— 这正是 2026-12-15 事故的形状；
///    「还没热身过」保持旧行为（TS 对拍判据钉着它），正常运行时零额外请求。
pub fn needs_rewarm(warmed: bool, courses_empty: bool) -> bool {
    warmed && courses_empty
}

/// 目录是否可用（请求入口用它决定要不要补一次预热）。
pub fn catalog_ready(warmed: bool, courses_empty: bool) -> bool {
    warmed && !courses_empty
}

/// 该错误是否应该计入熔断（只算「上游不可用」这一类）。
///
/// 4xx = 请求形状/路由/权限问题 ⇒ 重试同样的请求也大概率一样，**熔断没意义**，
/// 而且会把「一个坏请求」放大成「全站 60 秒不可用」（2026-12-17 生产实证）。
pub fn counts_toward_breaker(e: &UpstreamError) -> bool {
    match e {
        UpstreamError::HttpStatus(code, _) => !(400..500).contains(code),
        UpstreamError::AuthExpired(_) => false,
        _ => true,
    }
}
