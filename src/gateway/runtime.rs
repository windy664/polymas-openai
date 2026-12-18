//! runtime —— Gateway 运行时层（TS `src/gateway/runtime.ts`，426 行）。
//!
//! 范围：只搬**能离线对拍**的部分 —— 时钟与 io 全部注入。
//! ⛔ 不搬：锁 / stale-while-revalidate / 后台刷新 / 真打上游的 ask 装配 / HTTP 入口。
//!
//! ⚠️ 逐字照搬 Python（polymas_openai.py 的 Gateway），**包括它的 bug 与吞异常**：
//!    · `_breaker_open` / `_breaker_fail` / `_breaker_ok` / `_breaker_error`
//!    · `_timeout_for`（`int(cfg.timeout_for(x))`；任何异常 ⇒ 120）
//!    · `_long_ctx`（`len(q or "") >= int(cfg.timeout_long_chars)`；任何异常 ⇒ False）
//!    · `_trace`（记录构造 + 轮转 + 落盘；**任何失败都静默吞掉**）
//!    · 流事件 / cleanTime 都是**读走即清**

use crate::catalog::{CatalogPyError, truthy};
use crate::protocol::pyjson::{
    PyDict, PyNum, PyVal, py_float_repr, py_len, py_str as pyjson_str, py_strip,
};
use crate::protocol::pystr::{py_repr, py_slice, py_split_ws, py_str};

// ── Python 语义小助手 ────────────────────────────────────────────────

/// Python `type(v).__name__`。
pub fn py_type_name(v: &PyVal) -> &'static str {
    match v {
        PyVal::None => "NoneType",
        PyVal::Str(_) => "str",
        PyVal::Bool(_) => "bool",
        PyVal::Num(n) => {
            if n.is_float {
                "float"
            } else {
                "int"
            }
        }
        PyVal::List(_) => "list",
        PyVal::Dict(_) => "dict",
    }
}

/// Python `len(v)`：str 数**码点**；list / dict 数元素；其余抛 TypeError。
pub fn py_len_of(v: &PyVal) -> Result<usize, CatalogPyError> {
    match v {
        PyVal::Str(s) => Ok(py_len(s)),
        PyVal::List(items) => Ok(items.len()),
        PyVal::Dict(d) => Ok(d.len()),
        other => Err(CatalogPyError::new(
            "TypeError",
            format!("object of type '{}' has no len()", py_type_name(other)),
        )),
    }
}

/// Python `int(str)`：**非法即抛 ValueError**。
///
/// ⚠️ 只允许**单个**下划线夹在两个数字之间（`1__2` / `1_` / `_1` 都非法）；
///    只覆盖 base-10 ASCII 数字（Unicode 数字是已知缺口）。
fn py_int_from_str(s: &str) -> Result<f64, CatalogPyError> {
    let t = py_strip(s);
    let mut chars = t.chars().peekable();
    let ok = {
        let mut body = t;
        if let Some(rest) = t.strip_prefix('+').or_else(|| t.strip_prefix('-')) {
            body = rest;
        }
        if body.is_empty() {
            false
        } else {
            let bytes: Vec<char> = body.chars().collect();
            let mut i = 0usize;
            let mut digit_run = 0usize;
            let mut good = true;
            while i < bytes.len() {
                let c = bytes[i];
                if c.is_ascii_digit() {
                    digit_run += 1;
                    i += 1;
                    continue;
                }
                if c == '_' && digit_run > 0 && i + 1 < bytes.len() && bytes[i + 1].is_ascii_digit()
                {
                    digit_run = 0;
                    i += 1;
                    continue;
                }
                good = false;
                break;
            }
            good && digit_run > 0
        }
    };
    let _ = &mut chars;
    if !ok {
        return Err(CatalogPyError::new(
            "ValueError",
            format!(
                "invalid literal for int() with base 10: {}",
                py_repr(&PyVal::Str(s.to_owned()))
            ),
        ));
    }
    let cleaned: String = t.chars().filter(|c| *c != '_').collect();
    cleaned.parse::<f64>().map_err(|_| {
        CatalogPyError::new(
            "ValueError",
            format!(
                "invalid literal for int() with base 10: {}",
                py_repr(&PyVal::Str(s.to_owned()))
            ),
        )
    })
}

/// Python `int(v)`（**非法即抛**，类名照搬）。
pub fn py_int_of(v: &PyVal) -> Result<f64, CatalogPyError> {
    match v {
        PyVal::Bool(b) => Ok(if *b { 1.0 } else { 0.0 }),
        PyVal::Num(n) => {
            if !n.is_float {
                return Ok(n.raw.parse::<f64>().unwrap_or(f64::INFINITY));
            }
            let f = n.raw.parse::<f64>().unwrap_or(f64::NAN);
            if f.is_nan() {
                return Err(CatalogPyError::new(
                    "ValueError",
                    "cannot convert float NaN to integer",
                ));
            }
            if f.is_infinite() {
                return Err(CatalogPyError::new(
                    "OverflowError",
                    "cannot convert float infinity to integer",
                ));
            }
            Ok(f.trunc())
        }
        PyVal::Str(s) => py_int_from_str(s),
        other => Err(CatalogPyError::new(
            "TypeError",
            format!(
                "int() argument must be a string, a bytes-like object or a real number, not '{}'",
                py_type_name(other)
            ),
        )),
    }
}

/// Python `n >= b`（n 是 int）：b 不是数字 ⇒ TypeError。
pub fn py_ge_int(n: f64, b: &PyVal) -> Result<bool, CatalogPyError> {
    match b {
        PyVal::Bool(true) => Ok(n >= 1.0),
        PyVal::Bool(false) => Ok(n >= 0.0),
        PyVal::Num(num) => Ok(n >= num.raw.parse::<f64>().unwrap_or(f64::NAN)),
        other => Err(CatalogPyError::new(
            "TypeError",
            format!(
                "'>=' not supported between instances of 'int' and '{}'",
                py_type_name(other)
            ),
        )),
    }
}

/// Python `list(v)`：list / str / dict（取键）；其余抛 TypeError。
fn py_list_of(v: &PyVal) -> Result<Vec<PyVal>, CatalogPyError> {
    match v {
        PyVal::List(items) => Ok(items.clone()),
        PyVal::Str(s) => Ok(s.chars().map(|c| PyVal::Str(c.to_string())).collect()),
        PyVal::Dict(d) => Ok(d.keys().map(|k| PyVal::Str(k.clone())).collect()),
        other => Err(CatalogPyError::new(
            "TypeError",
            format!("'{}' object is not iterable", py_type_name(other)),
        )),
    }
}

/// Python `os.path.join(dir, name)`（name 是常量、不以 / 开头）。
fn py_join_dir(dir: &str, name: &str) -> String {
    if dir.is_empty() {
        return name.to_owned();
    }
    if dir.ends_with('/') {
        format!("{dir}{name}")
    } else {
        format!("{dir}/{name}")
    }
}

// ── 超时分档（Gateway 侧）───────────────────────────────────────────

/// 网关眼里的 cfg：**只需要这两个成员**（Python 侧也只用到这两个）。
pub trait GatewayCfg {
    fn timeout_for(&self, prompt_chars: &PyVal) -> PyVal;
    fn timeout_long_chars(&self) -> PyVal;
}

/// Python: `Gateway._timeout_for` ⇒ `int(cfg.timeout_for(x))`；**任何异常 ⇒ 120**。
pub fn gateway_timeout_for(cfg: &dyn GatewayCfg, prompt_chars: &PyVal) -> PyVal {
    match py_int_of(&cfg.timeout_for(prompt_chars)) {
        Ok(n) => PyVal::Num(PyNum::new(n.to_string())),
        Err(_) => PyVal::Num(PyNum::new("120")),
    }
}

/// Python: `Gateway._long_ctx`；**任何异常 ⇒ False**。
pub fn long_ctx(cfg: &dyn GatewayCfg, question: &PyVal) -> bool {
    let q = if truthy(question) {
        question.clone()
    } else {
        PyVal::Str(String::new())
    };
    let Some(n) = py_len_of(&q).ok() else {
        return false;
    };
    match py_int_of(&cfg.timeout_long_chars()) {
        Ok(b) => py_ge_int(n as f64, &PyVal::Num(PyNum::new(b.to_string()))).unwrap_or(false),
        Err(_) => false,
    }
}

/// Python Config 里超时相关的三个字段（PyVal：桩 / 半构造的 cfg 可以是任意值）。
#[derive(Debug, Clone, PartialEq)]
pub struct ConfigLike {
    pub timeout: PyVal,
    pub timeout_long: PyVal,
    pub timeout_long_chars: PyVal,
}

/// Python: `Config.timeout_for(prompt_chars)`。
///
/// ⚠️ `try` **只**包住 `int()`：`n >= timeout_long_chars` 若是「int vs 非数字」会**抛出去**。
pub fn cfg_timeout_for(cfg: &ConfigLike, prompt_chars: &PyVal) -> Result<PyVal, CatalogPyError> {
    let n = if truthy(prompt_chars) {
        py_int_of(prompt_chars).unwrap_or(0.0)
    } else {
        py_int_of(&PyVal::Num(PyNum::new("0"))).unwrap_or(0.0)
    };
    if py_ge_int(n, &cfg.timeout_long_chars)? {
        Ok(cfg.timeout_long.clone())
    } else {
        Ok(cfg.timeout.clone())
    }
}

/// Python: `TRACE_MAX_BYTES = int(os.environ.get(K) or 256 * 1024 * 1024)`。
pub fn trace_max_bytes(raw: Option<&str>) -> Result<f64, CatalogPyError> {
    let s = match raw {
        None | Some("") => "268435456",
        Some(v) => v,
    };
    py_int_of(&PyVal::Str(s.to_owned()))
}

// ── 熔断 ────────────────────────────────────────────────────────────

pub const BREAKER_FAILS: i64 = 3;
pub const BREAKER_TIMEOUT_FAILS: i64 = 6;
pub const BREAKER_COOLDOWN: f64 = 60.0;

#[derive(Debug, Clone, PartialEq)]
pub struct BreakerState {
    pub up_fails: i64,
    pub up_timeouts: i64,
    pub up_fail_at: f64,
}

/// Python: `Gateway.__init__` 里的初值。
pub fn new_breaker() -> BreakerState {
    BreakerState {
        up_fails: 0,
        up_timeouts: 0,
        up_fail_at: 0.0,
    }
}

/// Python: `Gateway._breaker_open`。
///
/// ⚠️ 两个门槛是 **or** 关系；开闸后看「距上次失败是否 < 60s」——
///    **`_breaker_ok` 不重置 `_up_fail_at`**。
pub fn breaker_open(s: &BreakerState, now: f64) -> bool {
    if s.up_fails < BREAKER_FAILS && s.up_timeouts < BREAKER_TIMEOUT_FAILS {
        return false;
    }
    (now - s.up_fail_at) < BREAKER_COOLDOWN
}

/// Python: `Gateway._breaker_fail(timeout, soft)`。
///
/// ⭐ 只有「超时 **且** 长上下文」才记超时；其余记硬失败。
pub fn breaker_fail(s: &mut BreakerState, now: f64, timeout: &PyVal, soft: &PyVal) {
    if truthy(timeout) && truthy(soft) {
        s.up_timeouts += 1;
    } else {
        s.up_fails += 1;
    }
    s.up_fail_at = now;
}

/// Python: `Gateway._breaker_ok`（⚠️ 只清两个计数，**不重置** `_up_fail_at`）。
pub fn breaker_ok(s: &mut BreakerState) {
    s.up_fails = 0;
    s.up_timeouts = 0;
}

/// Python: `Gateway._breaker_error` 的文案。
pub fn breaker_error_msg(s: &BreakerState) -> String {
    format!(
        "上游暂时不可用（连续失败 {} 次 / 超时 {} 次，{}s 内不再重试）。\
         这是 polymas 侧的网络/服务问题，不是请求本身的问题；\
         请稍后再试。",
        s.up_fails, s.up_timeouts, BREAKER_COOLDOWN as i64
    )
}

// ── thread-local 盒子（cleanTime + 流事件）────────────────────────────

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Tls {
    /// Python: `tls.clean_time`（**属性不存在** = None）
    pub clean_time: Option<PyVal>,
    /// Python: `tls.stream_events`（**属性不存在** = None）
    pub stream_events: Option<PyVal>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct TlsBox {
    /// None = Python 的 `getattr(self, "_tls", None)` 拿到 None（半构造网关）
    pub tls: Option<Tls>,
}

pub fn new_tls_box() -> TlsBox {
    TlsBox::default()
}

/// Python: `Gateway.set_clean_time` ⇒ `tls.clean_time = clean_time or ""`。
pub fn set_clean_time(box_: &mut TlsBox, clean_time: &PyVal) {
    let tls = box_.tls.get_or_insert_with(Tls::default);
    tls.clean_time = Some(if truthy(clean_time) {
        clean_time.clone()
    } else {
        PyVal::Str(String::new())
    });
}

/// Python: `Gateway._take_clean_time` —— **读走即清**。
pub fn take_clean_time(box_: &mut TlsBox) -> PyVal {
    let Some(tls) = box_.tls.as_mut() else {
        return PyVal::Str(String::new());
    };
    let ct = tls.clean_time.take().unwrap_or(PyVal::Str(String::new()));
    if truthy(&ct) {
        ct
    } else {
        PyVal::Str(String::new())
    }
}

/// Python: `Gateway._forward_clean_time`。
///
/// ⚠️ **即使是空串也要转**（顺手清掉上游可能残留的旧游标）。
pub fn forward_clean_time<F: FnMut(&PyVal)>(setter: Option<F>, clean_time: &PyVal) {
    let Some(mut setter) = setter else {
        return;
    };
    let v = if truthy(clean_time) {
        clean_time.clone()
    } else {
        PyVal::Str(String::new())
    };
    setter(&v);
}

// ── 上游「非答复」事件 ───────────────────────────────────────────────

/// Python: `Gateway._reset_stream_events`（每轮流式开始时调 ⇒ 不串到下一轮）。
pub fn reset_stream_events(box_: &mut TlsBox) {
    let tls = box_.tls.get_or_insert_with(Tls::default);
    tls.stream_events = Some(PyVal::List(Vec::new()));
}

/// Python: `Gateway._note_stream_event`。
///
/// ⚠️ text 不是字符串时**不吞**（Python 抛 AttributeError）。
/// ⚠️ 空白折叠用 Python 的 `str.split()`（不是 JS 的 `\s`），`[:80]` 按**码点**切。
pub fn note_stream_event(
    box_: &mut TlsBox,
    kind: &PyVal,
    text: &PyVal,
) -> Result<(), CatalogPyError> {
    let tls = box_.tls.get_or_insert_with(Tls::default);
    // ⚠️ 不能先 take：TS 是在**校验 text 之后**才 push ⇒ 抛异常时原有事件必须保留。
    match &tls.stream_events {
        None => tls.stream_events = Some(PyVal::List(Vec::new())),
        Some(PyVal::List(_)) => {}
        Some(other) => {
            let name = py_type_name(other);
            return Err(CatalogPyError::new(
                "AttributeError",
                format!("'{name}' object has no attribute 'append'"),
            ));
        }
    }
    let t = if truthy(text) {
        text.clone()
    } else {
        PyVal::Str(String::new())
    };
    let PyVal::Str(t) = &t else {
        return Err(CatalogPyError::new(
            "AttributeError",
            format!("'{}' object has no attribute 'split'", py_type_name(&t)),
        ));
    };
    let joined = py_split_ws(t).join(" ");
    let pair = PyVal::List(vec![
        PyVal::Str(py_str(kind)),
        PyVal::Str(py_slice(&joined, 0, Some(80))),
    ]);
    if let Some(PyVal::List(ev)) = &mut tls.stream_events {
        ev.push(pair);
    }
    Ok(())
}

/// Python: `Gateway.take_stream_events`（**读走即清**）。
pub fn take_stream_events(box_: &mut TlsBox) -> Vec<PyVal> {
    let Some(tls) = box_.tls.as_mut() else {
        return Vec::new();
    };
    let raw = tls.stream_events.take();
    let ev = match raw {
        Some(v) if truthy(&v) => py_list_of(&v).unwrap_or_default(),
        _ => Vec::new(),
    };
    tls.stream_events = Some(PyVal::List(Vec::new()));
    ev
}

// ── trace（默认关）──────────────────────────────────────────────────

pub trait TraceIo {
    fn makedirs(&self, dir: &str) -> Result<(), String>;
    fn exists(&self, path: &str) -> Result<bool, String>;
    fn getsize(&self, path: &str) -> Result<i64, String>;
    fn replace(&self, src: &str, dst: &str) -> Result<(), String>;
    fn append_utf8(&self, path: &str, text: &str) -> Result<(), String>;
    /// 按天归档（不是今天 ⇒ 改名 + 后台 gzip）。默认 no-op：判据桩不关心。
    fn archive_if_old(&self, _path: &str, _now: f64) {}
}

#[derive(Debug, Clone)]
pub struct TraceOpts {
    /// Python: `self.cfg.trace_dir`（假值 ⇒ 直接 return）
    pub trace_dir: PyVal,
    /// Python: `time.time()`
    pub now: f64,
    pub kind: PyVal,
    pub text: PyVal,
    /// Python: extra（dict / None / 其它；**非 dict 的真值 ⇒ `.items()` AttributeError**）
    pub extra: PyVal,
    /// Python: TRACE_MAX_BYTES
    pub max_bytes: f64,
}

/// Python: `Gateway._trace`。
///
/// ⚠️ **任何失败都静默吞掉** ⇒ 返回 void，判据只能看「目录里最后留下了什么」。
pub fn trace_write(io: &dyn TraceIo, o: &TraceOpts) {
    if !truthy(&o.trace_dir) {
        return;
    }
    let attempt = || -> Result<(), String> {
        let dir = py_str(&o.trace_dir);
        io.makedirs(&dir)?;
        let mut rec = PyDict::new();
        rec.set("ts", PyVal::Num(PyNum::new(py_float_repr(o.now))));
        rec.set("kind", o.kind.clone());
        let len = py_len_of(&o.text).map_err(|e| e.to_string())?;
        rec.set("len", PyVal::Num(PyNum::new(len.to_string())));
        rec.set("text", o.text.clone());
        if truthy(&o.extra) {
            let PyVal::Dict(extra) = &o.extra else {
                return Err("extra_not_dict".to_owned());
            };
            for (k, v) in extra.iter() {
                rec.set(k.clone(), v.clone());
            }
        }
        let line =
            crate::protocol::pyjson::py_dumps(&PyVal::Dict(rec)).map_err(|e| e.to_string())? + "\n";
        let path = py_join_dir(&dir, "upstream.jsonl");
        // ⭐ 2026-12-18：按天归档（先改名再按大小轮转；压缩在后台线程）
        io.archive_if_old(&path, o.now);
        if let Ok(true) = io.exists(&path)
            && let Ok(size) = io.getsize(&path)
            && size as f64 > o.max_bytes
        {
            let _ = io.replace(&path, &(path.clone() + ".1"));
        }
        io.append_utf8(&path, &line)?;
        Ok(())
    };
    let _ = attempt();
}

// 让 reader 知道这里刻意用了 pyjson 的 py_str 之外的两份 str：
// `py_str`（pystr）是 Python str()，`pyjson_str` 留给将来需要同形的地方。
#[allow(dead_code)]
fn _str_alias() -> String {
    pyjson_str(&PyVal::None)
}
