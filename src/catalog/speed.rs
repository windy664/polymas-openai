//! speed —— 用真实流量学出来的模型选择（auto 路由的自适应层）。
//! TS `src/catalog/speed.ts`（686 行）的逐条移植。
//!
//! ⭐ 五个必须记住的语义：
//! ① ok = 上游是否成功返回内容（不是「有没有调工具」）⇒ tool_ok 另记
//! ② 按 prompt 规模分桶；rank/pick 只看该桶，该桶没实测 ⇒ 退回静态先验
//! ③ 冷启动不探索；④ 探索优先挑「没测过的」；⑤ save 先读盘再按 (n, ts) 合并
//!
//! ⚠️ 与 TS/Python 的差异：
//!   · 文件系统通过 [`SpeedFs`] 注入（判据用内存 FS，生产用 [`RealSpeedFs`]）
//!   · 没有进程级单例（调用方显式持有 `SpeedRegistry`）

use std::collections::BTreeMap;

use crate::openai::pydump::{py_dump_indent, py_float_repr};
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_loads, py_slice, py_strip};
use crate::protocol::pystr::{py_float_strict, py_int_strict, py_str};

pub const PATH_ENV: &str = "POLYMAS_SPEED_FILE";
pub const DEFAULT_MIN_SAMPLES: i64 = 3;
pub const DEFAULT_SUCCESS_FLOOR: f64 = 0.8;
pub const DEFAULT_EXPLORE: f64 = 0.15;
pub const EMA_ALPHA: f64 = 0.3;
pub const BUCKET_EDGES: &[i64] = &[10000, 60000, 150000];
pub const BUCKET_NAMES: &[&str] = &["<1万字", "1-6万字", "6-15万字", "≥15万字"];

/// 带 Python 异常类名的错误（判据逐字比「抛不抛 + 类名」）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PyNamedError {
    pub py_name: String,
    pub message: String,
}

impl PyNamedError {
    pub fn new(py_name: &str, message: impl Into<String>) -> Self {
        Self {
            py_name: py_name.to_owned(),
            message: message.into(),
        }
    }
}

impl std::fmt::Display for PyNamedError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.py_name, self.message)
    }
}

impl std::error::Error for PyNamedError {}

// ── io / fs ─────────────────────────────────────────────────────────────

pub trait SpeedIo {
    fn now(&self) -> f64;
    fn random(&self) -> f64;
    /// Python `random.randint(lo, hi)`：**两端都含**。
    fn randint(&self, lo: i64, hi: i64) -> i64;
    fn env(&self) -> BTreeMap<String, String>;
}

pub trait SpeedFs {
    fn exists(&self, path: &str) -> bool;
    fn read(&self, path: &str) -> Result<String, String>;
    fn mkdir_p(&self, dir: &str) -> Result<(), String>;
    fn write(&self, path: &str, text: &str) -> Result<(), String>;
    fn rename(&self, from: &str, to: &str) -> Result<(), String>;
}

pub struct RealSpeedFs;

impl SpeedFs for RealSpeedFs {
    fn exists(&self, path: &str) -> bool {
        std::path::Path::new(path).exists()
    }
    fn read(&self, path: &str) -> Result<String, String> {
        std::fs::read_to_string(path).map_err(|e| e.to_string())
    }
    fn mkdir_p(&self, dir: &str) -> Result<(), String> {
        std::fs::create_dir_all(dir).map_err(|e| e.to_string())
    }
    fn write(&self, path: &str, text: &str) -> Result<(), String> {
        std::fs::write(path, text).map_err(|e| e.to_string())
    }
    fn rename(&self, from: &str, to: &str) -> Result<(), String> {
        crate::sys::replace_file(from, to).map_err(|e| e.to_string())
    }
}

// ── PyVal 数值辅助 ─────────────────────────────────────────────────────

fn num_int(n: f64) -> PyVal {
    PyVal::Num(PyNum::new((n as i64).to_string()))
}

fn num_float(n: f64) -> PyVal {
    PyVal::Num(PyNum::new(py_float_repr(n)))
}

/// Python `type(x).__name__`。
pub fn py_type_name(v: &PyVal) -> &'static str {
    match v {
        PyVal::None => "NoneType",
        PyVal::Bool(_) => "bool",
        PyVal::Str(_) => "str",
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

/// Python `str(v)`（None ⇒ "None"）。
pub fn str_of(v: &PyVal) -> String {
    py_str(v)
}

/// Python `bool(v)`（NaN 是 truthy）。
pub fn truthy(v: &PyVal) -> bool {
    match v {
        PyVal::None => false,
        PyVal::Bool(b) => *b,
        PyVal::Str(s) => !s.is_empty(),
        PyVal::Num(n) => {
            if n.is_float {
                n.raw.parse::<f64>().map(|f| f != 0.0).unwrap_or(true)
            } else {
                n.raw != "0" && n.raw != "-0"
            }
        }
        PyVal::List(l) => !l.is_empty(),
        PyVal::Dict(d) => !d.is_empty(),
    }
}

fn py_trunc_int(x: f64) -> Result<i64, PyNamedError> {
    if x.is_nan() {
        return Err(PyNamedError::new(
            "ValueError",
            "cannot convert float NaN to integer",
        ));
    }
    if x.is_infinite() {
        return Err(PyNamedError::new(
            "OverflowError",
            "cannot convert float infinity to integer",
        ));
    }
    Ok(x.trunc() as i64)
}

/// Python `int(x)`。
pub fn int_of(v: &PyVal) -> Result<i64, PyNamedError> {
    match v {
        PyVal::Bool(b) => Ok(if *b { 1 } else { 0 }),
        PyVal::Num(n) => py_trunc_int(n.raw.parse::<f64>().unwrap_or(f64::NAN)),
        PyVal::Str(s) => py_int_strict(s)
            .map(|f| f as i64)
            .map_err(|e| PyNamedError::new("ValueError", format!("{e:?}"))),
        other => Err(PyNamedError::new(
            "TypeError",
            format!(
                "int() argument must be a string, a bytes-like object or a real number, not '{}'",
                py_type_name(other)
            ),
        )),
    }
}

/// Python `float(x)`。
pub fn float_of(v: &PyVal) -> Result<f64, PyNamedError> {
    match v {
        PyVal::Bool(b) => Ok(if *b { 1.0 } else { 0.0 }),
        PyVal::Num(n) => Ok(n.raw.parse::<f64>().unwrap_or(f64::NAN)),
        PyVal::Str(s) => {
            py_float_strict(s).map_err(|e| PyNamedError::new("ValueError", format!("{e:?}")))
        }
        other => Err(PyNamedError::new(
            "TypeError",
            format!(
                "float() argument must be a string or a real number, not '{}'",
                py_type_name(other)
            ),
        )),
    }
}

fn int_or0(v: &PyVal) -> Result<i64, PyNamedError> {
    if truthy(v) { int_of(v) } else { Ok(0) }
}

fn float_get0(d: &PyDict, k: &str) -> Result<f64, PyNamedError> {
    if d.has(k) {
        float_of(d.get(k).unwrap())
    } else {
        float_of(&num_float(0.0))
    }
}

fn py_num_or_null(v: &PyVal) -> Option<f64> {
    match v {
        PyVal::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        PyVal::Num(n) => Some(n.raw.parse::<f64>().unwrap_or(f64::NAN)),
        _ => None,
    }
}

fn py_mul_float(x: f64, v: &PyVal) -> Result<f64, PyNamedError> {
    match py_num_or_null(v) {
        Some(n) => Ok(x * n),
        None => Err(PyNamedError::new(
            "TypeError",
            format!(
                "unsupported operand type(s) for *: 'float' and '{}'",
                py_type_name(v)
            ),
        )),
    }
}

fn py_div(v: &PyVal, n: f64) -> Result<f64, PyNamedError> {
    match py_num_or_null(v) {
        Some(x) => Ok(x / n),
        None => Err(PyNamedError::new(
            "TypeError",
            format!(
                "unsupported operand type(s) for /: '{}' and 'int'",
                py_type_name(v)
            ),
        )),
    }
}

fn py_max1(v: &PyVal) -> Result<f64, PyNamedError> {
    match py_num_or_null(v) {
        Some(x) => Ok(if x > 1.0 { x } else { 1.0 }),
        None => Err(PyNamedError::new(
            "TypeError",
            format!(
                "'>' not supported between instances of '{}' and 'int'",
                py_type_name(v)
            ),
        )),
    }
}

fn py_eq(a: &PyVal, b: &PyVal) -> bool {
    match (py_num_or_null(a), py_num_or_null(b)) {
        (Some(x), Some(y)) => x == y,
        _ => a == b,
    }
}

fn py_lt(a: &PyVal, b: &PyVal) -> Result<bool, PyNamedError> {
    match (py_num_or_null(a), py_num_or_null(b)) {
        (Some(x), Some(y)) => Ok(x < y),
        _ => {
            if let (PyVal::Str(x), PyVal::Str(y)) = (a, b) {
                return Ok(x < y);
            }
            Err(PyNamedError::new(
                "TypeError",
                format!(
                    "'<' not supported between instances of '{}' and '{}'",
                    py_type_name(a),
                    py_type_name(b)
                ),
            ))
        }
    }
}

fn dict_or_empty(v: Option<&PyVal>) -> Result<PyDict, PyNamedError> {
    match v {
        None => Ok(PyDict::new()),
        Some(PyVal::None) => Ok(PyDict::new()),
        Some(d @ PyVal::Dict(_)) => {
            if let PyVal::Dict(dd) = d {
                Ok(dd.clone())
            } else {
                unreachable!()
            }
        }
        Some(other) => {
            if truthy(other) {
                Err(PyNamedError::new(
                    "AttributeError",
                    "object has no attribute 'get'",
                ))
            } else {
                Ok(PyDict::new())
            }
        }
    }
}

fn shallow_copy(d: &PyDict) -> PyDict {
    let mut o = PyDict::new();
    for (k, v) in d.iter() {
        o.set(k.clone(), v.clone());
    }
    o
}

// ── 公共函数 ───────────────────────────────────────────────────────────

/// Python `default_path()`。
pub fn default_path(env: &BTreeMap<String, String>) -> String {
    let raw = env.get(PATH_ENV).cloned().unwrap_or_default();
    let s = py_strip(&raw);
    if !s.is_empty() {
        return s.to_owned();
    }
    // ⚠️ HOME 存在时**原样用**（含空串），只有缺失才走平台默认（同上：与 TS 一致）。
    let home = match env.get("HOME") {
        Some(v) => v.clone(),
        None => crate::sys::home_dir_from(&|k| env.get(k).cloned())
            .or_else(crate::sys::home_dir)
            .unwrap_or_default(),
    };
    format!("{home}/.local/share/polymas-openai/speed.json")
}

/// Python `bucket_of(prompt_chars)` ⇒ 0..3。
pub fn bucket_of(prompt_chars: &PyVal) -> i64 {
    let n = if truthy(prompt_chars) {
        int_of(prompt_chars).unwrap_or(0)
    } else {
        0
    };
    for (i, edge) in BUCKET_EDGES.iter().enumerate() {
        if n < *edge {
            return i as i64;
        }
    }
    BUCKET_EDGES.len() as i64
}

/// Python `bucket_label(idx)`：越界 / 非法 ⇒ `str(idx)`。
pub fn bucket_label(idx: &PyVal) -> String {
    let parsed = int_of(idx).and_then(|mut i| {
        if i < 0 {
            i += BUCKET_NAMES.len() as i64;
        }
        if i < 0 || i >= BUCKET_NAMES.len() as i64 {
            Err(PyNamedError::new("IndexError", "tuple index out of range"))
        } else {
            Ok(i)
        }
    });
    match parsed {
        Ok(i) => BUCKET_NAMES[i as usize].to_owned(),
        Err(_) => str_of(idx),
    }
}

/// Python `_new_stats()`（键序逐字照搬）。
pub fn new_stats() -> PyDict {
    let mut d = PyDict::new();
    d.set("n", num_int(0.0));
    d.set("ok", num_int(0.0));
    d.set("tool_ok", num_int(0.0));
    d.set("ema", num_float(0.0));
    d.set("last", num_float(0.0));
    d.set("last_ok", PyVal::Bool(true));
    d.set("last_tool_ok", PyVal::Bool(false));
    d.set("ts", num_float(0.0));
    d.set("buckets", PyVal::Dict(PyDict::new()));
    d
}

/// Python `_apply(st, seconds, ok, tool_ok)`。
fn apply(
    st: &mut PyDict,
    seconds: f64,
    ok: bool,
    tool_ok: bool,
    now: f64,
) -> Result<(), PyNamedError> {
    let n = int_or0(st.get("n").unwrap_or(&PyVal::None))? + 1;
    st.set("n", num_int(n as f64));
    st.set("ts", num_float(now));
    if ok {
        st.set(
            "ok",
            num_int(int_or0(st.get("ok").unwrap_or(&PyVal::None))? as f64 + 1.0),
        );
    }
    if tool_ok {
        st.set(
            "tool_ok",
            num_int(int_or0(st.get("tool_ok").unwrap_or(&PyVal::None))? as f64 + 1.0),
        );
    }
    if n == 1 {
        st.set("ema", num_float(EMA_ALPHA * seconds));
    } else {
        if !st.has("ema") {
            return Err(PyNamedError::new("KeyError", "'ema'"));
        }
        let prev = st.get("ema").unwrap().clone();
        st.set(
            "ema",
            num_float(py_mul_float(1.0 - EMA_ALPHA, &prev)? + EMA_ALPHA * seconds),
        );
    }
    st.set("last", num_float(seconds));
    st.set("last_ok", PyVal::Bool(ok));
    st.set("last_tool_ok", PyVal::Bool(tool_ok));
    Ok(())
}

fn read_disk(fs: &dyn SpeedFs, path: &str) -> PyDict {
    let mut out = PyDict::new();
    if !fs.exists(path) {
        return out;
    }
    let Ok(raw) = fs.read(path) else {
        return out;
    };
    let Ok(parsed) = py_loads(&raw) else {
        return out;
    };
    let PyVal::Dict(root) = parsed else {
        return out;
    };
    let Some(PyVal::Dict(st)) = root.get("stats") else {
        return out;
    };
    for (k, v) in st.iter() {
        if let PyVal::Dict(vd) = v {
            out.set(k.clone(), PyVal::Dict(shallow_copy(vd)));
        }
    }
    out
}

fn tuple_ge(y: (i64, f64), x: (i64, f64)) -> bool {
    if y.0 != x.0 {
        return y.0 > x.0;
    }
    if y.1 != x.1 {
        return y.1 > x.1;
    }
    true
}

/// Python `_merge(a, b)`：按 (n, ts) 取样本更多/更新的那份；逐桶也合并。
fn merge(a: &PyDict, b: &PyDict) -> Result<PyDict, PyNamedError> {
    let mut out = PyDict::new();
    let mut keys: Vec<String> = a.keys().cloned().collect();
    for k in b.keys() {
        if !a.has(k) {
            keys.push(k.clone());
        }
    }
    for m in keys {
        let ra = dict_or_empty(a.get(&m))?;
        let rb = dict_or_empty(b.get(&m))?;
        if !a.get(&m).is_some_and(truthy) {
            out.set(m, PyVal::Dict(shallow_copy(&rb)));
            continue;
        }
        if !b.get(&m).is_some_and(truthy) {
            out.set(m, PyVal::Dict(shallow_copy(&ra)));
            continue;
        }
        let ka = (
            int_or0(ra.get("n").unwrap_or(&PyVal::None))?,
            float_get0(&ra, "ts")?,
        );
        let kb = (
            int_or0(rb.get("n").unwrap_or(&PyVal::None))?,
            float_get0(&rb, "ts")?,
        );
        let mut merged = shallow_copy(if tuple_ge(kb, ka) { &rb } else { &ra });
        let ba = dict_or_empty(ra.get("buckets"))?;
        let bb = dict_or_empty(rb.get("buckets"))?;
        let mut buckets = PyDict::new();
        let mut bks: Vec<String> = ba.keys().cloned().collect();
        for k in bb.keys() {
            if !ba.has(k) {
                bks.push(k.clone());
            }
        }
        for bk in bks {
            let x = dict_or_empty(ba.get(&bk))?;
            let y = dict_or_empty(bb.get(&bk))?;
            if !ba.get(&bk).is_some_and(truthy) {
                buckets.set(bk, PyVal::Dict(shallow_copy(&y)));
                continue;
            }
            if !bb.get(&bk).is_some_and(truthy) {
                buckets.set(bk, PyVal::Dict(shallow_copy(&x)));
                continue;
            }
            let kx = (
                int_or0(x.get("n").unwrap_or(&PyVal::None))?,
                float_get0(&x, "ts")?,
            );
            let ky = (
                int_or0(y.get("n").unwrap_or(&PyVal::None))?,
                float_get0(&y, "ts")?,
            );
            buckets.set(
                bk,
                PyVal::Dict(shallow_copy(if tuple_ge(ky, kx) { &y } else { &x })),
            );
        }
        merged.set("buckets", PyVal::Dict(buckets));
        out.set(m, PyVal::Dict(merged));
    }
    Ok(out)
}

fn view_from(stats: &PyDict, model: &str, bucket: Option<i64>) -> PyDict {
    let Some(PyVal::Dict(st)) = stats.get(model) else {
        return PyDict::new();
    };
    let Some(b) = bucket else {
        return st.clone();
    };
    match st.get("buckets") {
        Some(PyVal::Dict(bk)) => match bk.get(&b.to_string()) {
            Some(PyVal::Dict(v)) => v.clone(),
            _ => PyDict::new(),
        },
        _ => PyDict::new(),
    }
}

// ── SpeedRegistry ──────────────────────────────────────────────────────

pub struct SpeedRegistry {
    pub path: String,
    pub min_samples: i64,
    pub explore: f64,
    pub success_floor: f64,
    pub tool_floor: f64,
    pub stats: PyDict,
}

impl SpeedRegistry {
    pub fn new(
        io: &dyn SpeedIo,
        fs: &dyn SpeedFs,
        path: Option<&str>,
        min_samples: i64,
        explore: f64,
        success_floor: f64,
        tool_floor: f64,
    ) -> Self {
        let path_owned = match path {
            Some(p) if truthy(&PyVal::Str(p.to_owned())) => p.to_owned(),
            _ => default_path(&io.env()),
        };
        let stats = read_disk(fs, &path_owned);
        Self {
            path: path_owned,
            min_samples,
            explore,
            success_floor,
            tool_floor,
            stats,
        }
    }

    /// Python `record(...)`。
    #[allow(clippy::too_many_arguments)]
    pub fn record(
        &mut self,
        io: &dyn SpeedIo,
        fs: &dyn SpeedFs,
        model: &PyVal,
        seconds: &PyVal,
        ok: &PyVal,
        tool_ok: &PyVal,
        prompt_chars: &PyVal,
    ) -> Result<(), PyNamedError> {
        let fallback = PyVal::Str(String::new());
        let model_v = if truthy(model) { model } else { &fallback };
        let m = py_strip(&str_of(model_v)).to_owned();
        if m.is_empty() {
            return Ok(());
        }
        let Ok(s) = float_of(seconds) else {
            return Ok(());
        };
        let tk = if matches!(tool_ok, PyVal::None) {
            truthy(ok)
        } else {
            truthy(tool_ok)
        };
        let b = bucket_of(prompt_chars);

        let mut st = match self.stats.get(&m) {
            Some(PyVal::Dict(st)) => st.clone(),
            Some(_) => {
                return Err(PyNamedError::new(
                    "AttributeError",
                    "object has no attribute 'get'",
                ));
            }
            None => new_stats(),
        };
        if !st.has("buckets") {
            st.set("buckets", PyVal::Dict(PyDict::new()));
        }
        if let Err(e) = apply(&mut st, s, truthy(ok), tk, io.now()) {
            // Python 是就地改共享 dict ⇒ 抛之前已经改过的字段必须留下
            self.stats.set(m, PyVal::Dict(st));
            return Err(e);
        }
        let mut bk_root = match st.get("buckets") {
            Some(PyVal::Dict(d)) => d.clone(),
            _ => {
                self.stats.set(m, PyVal::Dict(st));
                return Err(PyNamedError::new(
                    "AttributeError",
                    "object has no attribute 'setdefault'",
                ));
            }
        };
        let mut bk = match bk_root.get(&b.to_string()) {
            Some(PyVal::Dict(d)) => d.clone(),
            Some(_) => {
                self.stats.set(m, PyVal::Dict(st));
                return Err(PyNamedError::new(
                    "AttributeError",
                    "object has no attribute 'get'",
                ));
            }
            None => new_stats(),
        };
        if let Err(e) = apply(&mut bk, s, truthy(ok), tk, io.now()) {
            bk_root.set(b.to_string(), PyVal::Dict(bk));
            st.set("buckets", PyVal::Dict(bk_root));
            self.stats.set(m, PyVal::Dict(st));
            return Err(e);
        }
        bk_root.set(b.to_string(), PyVal::Dict(bk));
        st.set("buckets", PyVal::Dict(bk_root));
        self.stats.set(m, PyVal::Dict(st));
        self.save(io, fs);
        Ok(())
    }

    /// Python `snapshot()`：**浅**拷贝。
    pub fn snapshot(&self) -> PyDict {
        let mut out = PyDict::new();
        for (k, v) in self.stats.iter() {
            out.set(
                k.clone(),
                match v {
                    PyVal::Dict(d) => PyVal::Dict(shallow_copy(d)),
                    other => other.clone(),
                },
            );
        }
        out
    }

    /// Python `bucket_stats()`（诊断用）。
    pub fn bucket_stats(&self) -> PyDict {
        let mut out = PyDict::new();
        for (m, st_v) in self.stats.iter() {
            let st = dict_or_empty(Some(st_v)).unwrap_or_default();
            let bk = dict_or_empty(st.get("buckets")).unwrap_or_default();
            let mut o = PyDict::new();
            for (k, v) in bk.iter() {
                o.set(
                    k.clone(),
                    match v {
                        PyVal::Dict(d) => PyVal::Dict(shallow_copy(d)),
                        other => other.clone(),
                    },
                );
            }
            out.set(m.clone(), PyVal::Dict(o));
        }
        out
    }

    /// Python `rank(codes, static_order, prompt_chars=None)`。
    pub fn rank(
        &self,
        codes: &[PyVal],
        static_order: &[PyVal],
        prompt_chars: Option<&PyVal>,
    ) -> Result<Vec<String>, PyNamedError> {
        let mut cands: Vec<String> = Vec::new();
        for m0 in static_order.iter().chain(codes.iter()) {
            let fallback = PyVal::Str(String::new());
            let m0v = if truthy(m0) { m0 } else { &fallback };
            let m = py_strip(&py_str(m0v)).to_owned();
            let in_codes = codes.iter().any(|c| py_str(c) == m);
            if !m.is_empty() && in_codes && !cands.contains(&m) {
                cands.push(m);
            }
        }
        if cands.is_empty() {
            return Ok(cands);
        }
        // ⚠️ TS 是 `promptChars === null || undefined ? null : bucketOf(...)` ⇒
        //    `PyVal::None` 必须当 null（不是 bucket 0）。2026-12-14 由 speed 对拍抓到。
        let bucket = prompt_chars
            .filter(|v| !matches!(v, PyVal::None))
            .map(bucket_of);
        let stats = self.snapshot();
        let mut measured: Vec<String> = Vec::new();
        for m in &cands {
            let st = dict_or_empty(stats.get(m))?;
            let n = match bucket {
                None => int_or0(st.get("n").unwrap_or(&PyVal::None))?,
                Some(b) => {
                    let bk = dict_or_empty(st.get("buckets"))?;
                    let bst = dict_or_empty(bk.get(&b.to_string()))?;
                    int_or0(bst.get("n").unwrap_or(&PyVal::None))?
                }
            };
            if n >= self.min_samples {
                measured.push(m.clone());
            }
        }
        if measured.is_empty() {
            return Ok(cands);
        }

        let score = |m: &str| -> Result<(i64, i64, PyVal, String), PyNamedError> {
            let st = view_from(&stats, m, bucket);
            let n = py_max1(st.get("n").unwrap_or(&PyVal::Num(PyNum::new("0"))))?;
            let rate = py_div(st.get("ok").unwrap_or(&PyVal::Num(PyNum::new("0"))), n)?;
            let good = rate >= self.success_floor;
            let trate = py_div(st.get("tool_ok").unwrap_or(&PyVal::Num(PyNum::new("0"))), n)?;
            let tbad = if self.tool_floor > 0.0 && trate < self.tool_floor {
                1
            } else {
                0
            };
            let ema = st.get("ema").cloned().unwrap_or(num_float(0.0));
            Ok((if good { 0 } else { 1 }, tbad, ema, m.to_owned()))
        };

        type Scored = (String, usize, (i64, i64, PyVal, String));
        let mut scored: Vec<Scored> = Vec::new();
        for (i, m) in measured.iter().enumerate() {
            scored.push((m.clone(), i, score(m)?));
        }
        // Python 稳定排序：逐项比较 (good, tbad, ema)，最后按名字，再按原序。
        let mut sorted: Vec<Scored> = Vec::new();
        for item in scored {
            let mut pos = sorted.len();
            for (idx, existing) in sorted.iter().enumerate() {
                if cmp_score(&item.2, &existing.2)? == std::cmp::Ordering::Less {
                    pos = idx;
                    break;
                }
            }
            sorted.insert(pos, item);
        }
        let sorted_names: Vec<String> = sorted.into_iter().map(|x| x.0).collect();
        let rest: Vec<String> = cands
            .iter()
            .filter(|m| !sorted_names.contains(m))
            .cloned()
            .collect();
        let mut out = sorted_names;
        out.extend(rest);
        Ok(out)
    }

    /// Python `pick(codes, static_order, prompt_chars=None, tool_floor=None)`。
    pub fn pick(
        &mut self,
        io: &dyn SpeedIo,
        codes: &[PyVal],
        static_order: &[PyVal],
        prompt_chars: Option<&PyVal>,
        tool_floor: Option<&PyVal>,
    ) -> Result<String, PyNamedError> {
        if let Some(tf) = tool_floor
            && !matches!(tf, PyVal::None)
        {
            self.tool_floor = float_of(tf)?;
        }
        let ranked = self.rank(codes, static_order, prompt_chars)?;
        if ranked.is_empty() {
            return Ok(String::new());
        }
        if ranked.len() == 1 || self.explore <= 0.0 {
            return Ok(ranked[0].clone());
        }
        // ⚠️ TS 是 `promptChars === null || undefined ? null : bucketOf(...)` ⇒
        //    `PyVal::None` 必须当 null（不是 bucket 0）。2026-12-14 由 speed 对拍抓到。
        let bucket = prompt_chars
            .filter(|v| !matches!(v, PyVal::None))
            .map(bucket_of);
        let stats = self.snapshot();
        let mut measured: Vec<String> = Vec::new();
        for m in &ranked {
            let st = view_from(&stats, m, bucket);
            if int_or0(st.get("n").unwrap_or(&PyVal::None))? >= self.min_samples {
                measured.push(m.clone());
            }
        }
        if measured.is_empty() {
            return Ok(ranked[0].clone());
        }
        if io.random() < self.explore {
            let unknown: Vec<&String> = ranked.iter().filter(|m| !measured.contains(m)).collect();
            if !unknown.is_empty() {
                let hi = std::cmp::min(2, unknown.len() as i64 - 1);
                let idx = io.randint(0, hi) as usize;
                return Ok(unknown[idx].clone());
            }
            return Ok(ranked[0].clone());
        }
        Ok(ranked[0].clone())
    }

    /// Python `save()`：先读盘再按 (n, ts) 合并 ⇒ 计数只增不减。
    pub fn save(&mut self, io: &dyn SpeedIo, fs: &dyn SpeedFs) {
        let Ok(()) = (|| -> Result<(), PyNamedError> {
            let dir = dirname_of(&self.path);
            fs.mkdir_p(if dir.is_empty() { "." } else { &dir })
                .map_err(|e| PyNamedError::new("OSError", e))?;
            let disk = read_disk(fs, &self.path);
            let merged = merge(&disk, &self.snapshot())?;
            let tmp = self.path.clone() + ".tmp";
            let mut out = PyDict::new();
            out.set("saved_at", num_float(io.now()));
            out.set("stats", PyVal::Dict(merged.clone()));
            let text = py_dump_indent(&PyVal::Dict(out), 2)
                .map_err(|e| PyNamedError::new("Error", format!("{e:?}")))?;
            fs.write(&tmp, &text)
                .map_err(|e| PyNamedError::new("OSError", e))?;
            fs.rename(&tmp, &self.path)
                .map_err(|e| PyNamedError::new("OSError", e))?;
            self.stats = merged;
            Ok(())
        })() else {
            return;
        };
    }
}

fn cmp_score(
    a: &(i64, i64, PyVal, String),
    b: &(i64, i64, PyVal, String),
) -> Result<std::cmp::Ordering, PyNamedError> {
    if !py_eq(
        &PyVal::Num(PyNum::new(a.0.to_string())),
        &PyVal::Num(PyNum::new(b.0.to_string())),
    ) {
        return Ok(if a.0 < b.0 {
            std::cmp::Ordering::Less
        } else {
            std::cmp::Ordering::Greater
        });
    }
    if !py_eq(
        &PyVal::Num(PyNum::new(a.1.to_string())),
        &PyVal::Num(PyNum::new(b.1.to_string())),
    ) {
        return Ok(if a.1 < b.1 {
            std::cmp::Ordering::Less
        } else {
            std::cmp::Ordering::Greater
        });
    }
    if py_eq(&a.2, &b.2) {
        return Ok(a.3.cmp(&b.3));
    }
    Ok(if py_lt(&a.2, &b.2)? {
        std::cmp::Ordering::Less
    } else {
        std::cmp::Ordering::Greater
    })
}

fn dirname_of(path: &str) -> String {
    match path.rfind('/') {
        Some(0) => "/".to_owned(),
        Some(i) => path[..i].to_owned(),
        None => String::new(),
    }
}

/// Python `enabled()`：开关（默认**关**）。
pub fn enabled(env: &BTreeMap<String, String>) -> bool {
    let raw = env.get("POLYMAS_AUTO_SPEED").cloned().unwrap_or_default();
    let s = py_strip(&raw);
    !s.is_empty() && s != "0"
}

/// Python 模块级 `pick(...)`；开关关 ⇒ 纯静态表 = 旧行为。
pub fn pick_with(
    io: &dyn SpeedIo,
    reg: &mut SpeedRegistry,
    env: &BTreeMap<String, String>,
    codes: &[PyVal],
    static_order: &[PyVal],
    prompt_chars: Option<&PyVal>,
    tool_floor: Option<&PyVal>,
) -> Result<String, PyNamedError> {
    if !enabled(env) {
        for m in static_order {
            if codes.iter().any(|c| py_str(c) == py_str(m)) {
                return Ok(py_str(m));
            }
        }
        return Ok(if codes.is_empty() {
            String::new()
        } else {
            py_str(&codes[0])
        });
    }
    reg.pick(io, codes, static_order, prompt_chars, tool_floor)
}

// 让未使用的导入不触发 lint（py_slice 在 PyVal 侧解析里备用）。
#[allow(dead_code)]
fn _slice_probe(s: &str) -> String {
    py_slice(s, 0, None)
}
