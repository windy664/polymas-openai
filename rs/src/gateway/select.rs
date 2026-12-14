//! select —— 显式选路（TS `src/gateway/select.ts`，492 行）。
//!
//! ⚠️ 逐字照搬 Python（polymas_openai.py 的 Gateway）：`split_model` /
//!    `_match_model_code` / `alias_table` / `resolve` 的匹配与 target 构造 /
//!    `upstream_model_codes` / `upstream_models`。
//! ⛔ **不搬**：缓存 / 锁 / 线程 / TTL（那些留给影子对拍）。
//!
//! ⚠️ **本刀缺口**：`catalogAssemble`（原 399–426 行）依赖
//!    `catalog.buildCombinedAliases`（含 GB2312 拼音表），等 catalog 那一刀一起搬。

use std::collections::{BTreeMap, BTreeSet, HashSet};

use crate::catalog::{CatalogPyError, build_combined_aliases, py_iter, str_of, str_or, truthy};
use crate::protocol::pyjson::{PyDict, PyNum, PyVal};

// ── 静态基线表（Python: COURSE_ALIAS_PREFIX 等；数组顺序 = dict 插入序）──────

pub static COURSE_ALIAS_PREFIX: &[(&str, &str)] = &[
    ("网络空间安全导论", "netsec"),
    ("思想道德与法治", "ideology"),
    ("国家安全教育", "security"),
    ("职业生涯规划", "career"),
    ("程序设计基础", "cs"),
    ("高等数学I", "math"),
];

/// ⭐ 可切模型的课（= 4 门课代表）⇒ 图谱课不进这张表
pub static SWITCHABLE_COURSE_ALIASES: &[(&str, &str)] = &[
    ("网络空间安全导论", "netsec"),
    ("思想道德与法治", "ideology"),
    ("国家安全教育", "security"),
    ("职业生涯规划", "career"),
];

pub static COMBO_MODEL_ALIASES: &[(&str, &str)] = &[
    ("glm", "glm-5.3"),
    ("qwen", "qwen3.8-max"),
    ("qwen37", "qwen3.7-max"),
    ("doubao", "Doubao-Seed-2.1-pro"),
];

pub static KG_COURSE_ALIASES: &[(&str, &str)] = &[("程序设计基础", "cs"), ("高等数学I", "math")];

pub static KG_COMBO_MODEL_ALIASES: &[(&str, &str)] = &[
    ("kimi", "kg-kimi"),
    ("doubao", "kg-doubao"),
    ("tongyi", "kg-tongyi"),
    ("wenxin", "kg-wenxin"),
    ("deepseek", "kg-deepseek"),
];

/// 网关模型码 → 上游 model 值（2026-12-03 逐个实测过的白名单）
pub static KG_ASSISTANT_MODELS: &[(&str, &str)] = &[
    ("kg-kimi", "KIMI"),
    ("kg-doubao", "豆包"),
    ("kg-tongyi", "通义千问"),
    ("kg-wenxin", "文心一言"),
    ("kg-deepseek", "DeepSeek"),
    ("kg-damingbai", "damingbai"),
    ("kg-bot", "bot"),
];

// ── Python 语义小助手 ────────────────────────────────────────────────

fn py_type_name(v: &PyVal) -> &'static str {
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

/// Python `v.get(k)` —— v 不是 dict 就抛 AttributeError（照搬，不兜底）。
fn dict_of(v: &PyVal) -> Result<&PyDict, CatalogPyError> {
    match v {
        PyVal::Dict(d) => Ok(d),
        other => Err(CatalogPyError::new(
            "AttributeError",
            format!("'{}' object has no attribute 'get'", py_type_name(other)),
        )),
    }
}

/// Python `d[k]` —— 缺键抛 KeyError。
fn py_index_key<'a>(d: &'a PyDict, k: &str) -> Result<&'a PyVal, CatalogPyError> {
    d.get(k)
        .ok_or_else(|| CatalogPyError::new("KeyError", k.to_owned()))
}

/// Python `d.get(k, "")` 的 JS 版 `d.get(k)`（缺键 ⇒ `PyVal::None`）。
fn get_or_none<'a>(d: &'a PyDict, k: &str) -> &'a PyVal {
    static NONE: PyVal = PyVal::None;
    d.get(k).unwrap_or(&NONE)
}

/// Python `str(d.get(k, ""))` —— **缺键给空串**，键在但值是 None ⇒ "None"。
fn get_str_default(d: &PyDict, k: &str) -> String {
    if d.has(k) {
        str_of(get_or_none(d, k))
    } else {
        String::new()
    }
}

fn to_num(v: &PyVal) -> Option<f64> {
    match v {
        PyVal::Num(n) => n.raw.parse::<f64>().ok(),
        PyVal::Bool(true) => Some(1.0),
        PyVal::Bool(false) => Some(0.0),
        _ => None,
    }
}

/// Python `a == b`（只覆盖本模块会用到的类型）。
///
/// ⚠️ 数字 / 布尔跨类型相等（1 == 1.0 == True），NaN != NaN；
///    list / dict 的**结构**相等不实现（TS 那边是引用相等）。
fn py_eq(a: &PyVal, b: &PyVal) -> bool {
    if let (Some(na), Some(nb)) = (to_num(a), to_num(b)) {
        return na == nb;
    }
    match (a, b) {
        (PyVal::Str(x), PyVal::Str(y)) => x == y,
        (PyVal::Bool(x), PyVal::Bool(y)) => x == y,
        (PyVal::None, PyVal::None) => true,
        _ => false,
    }
}

// ── 别名表 ──────────────────────────────────────────────────────────

/// Python `_build_model_aliases()` ⇒ MODEL_ALIASES（插入序有意义）。
pub fn build_static_aliases() -> PyDict {
    let mut a = PyDict::new();
    for (course, prefix) in COURSE_ALIAS_PREFIX {
        a.set(*prefix, PyVal::Str((*course).to_owned()));
    }
    for (course, prefix) in SWITCHABLE_COURSE_ALIASES {
        for (suffix, model) in COMBO_MODEL_ALIASES {
            a.set(
                format!("{prefix}-{suffix}"),
                PyVal::Str(format!("{course}/{model}")),
            );
        }
    }
    for (course, prefix) in KG_COURSE_ALIASES {
        for (suffix, model) in KG_COMBO_MODEL_ALIASES {
            a.set(
                format!("{prefix}-{suffix}"),
                PyVal::Str(format!("{course}/{model}")),
            );
        }
    }
    a
}

/// Python `kg_assistant_models()`。
pub fn kg_assistant_models() -> Vec<PyVal> {
    let mut out: Vec<PyVal> = Vec::new();
    for (code, val) in KG_ASSISTANT_MODELS {
        let mut d = PyDict::new();
        d.set("modelCode", PyVal::Str((*code).to_owned()));
        d.set(
            "modelName",
            PyVal::Str(format!("{val}（图谱课·AI 学伴路）")),
        );
        d.set("reasoningEffort", PyVal::Str(String::new()));
        d.set("kind", PyVal::Str("kg".to_owned()));
        out.push(PyVal::Dict(d));
    }
    out
}

/// Python `Gateway.alias_table()`。
///
/// ⚠️ 静态基线优先（setdefault）⇒ 旧配置里的别名永远不会失效；探测表只补新的。
/// ⚠️ 探测表不是 dict（含 missing / None）⇒ 只剩静态基线（TS 的 `.items()` 抛错被吞）。
pub fn alias_table(base: &PyDict, cat_aliases: Option<&PyVal>) -> PyDict {
    let mut tbl = PyDict::new();
    for (k, v) in base.iter() {
        tbl.set(k.clone(), v.clone());
    }
    let Some(PyVal::Dict(cat)) = cat_aliases else {
        return tbl;
    };
    for (k, v) in cat.iter() {
        if !tbl.has(k) {
            tbl.set(k.clone(), v.clone());
        }
    }
    tbl
}

// ── 模型码匹配 / model 字段拆分 ─────────────────────────────────────

/// Python `Gateway._match_model_code`。
///
/// ⚠️ `codes = None` = 「拿不到模型码集合」⇒ 返回 ""。
/// ⚠️ Python 遍历的是 **set**（哈希序）⇒ 若集合里有两个只差大小写的码，
///    返回哪个不可复现；判据里不许造这种输入。
pub fn match_model_code(
    s: &PyVal,
    codes: Option<&BTreeSet<String>>,
) -> Result<String, CatalogPyError> {
    if !truthy(s) {
        return Ok(String::new());
    }
    let Some(codes) = codes else {
        return Ok(String::new());
    };
    let PyVal::Str(sv) = s else {
        if matches!(s, PyVal::List(_) | PyVal::Dict(_)) {
            return Err(CatalogPyError::new(
                "TypeError",
                format!("unhashable type: '{}'", py_type_name(s)),
            ));
        }
        return Err(CatalogPyError::new(
            "AttributeError",
            format!("'{}' object has no attribute 'lower'", py_type_name(s)),
        ));
    };
    if codes.contains(sv) {
        return Ok(sv.clone());
    }
    let low = sv.to_lowercase();
    for c in codes {
        if c.to_lowercase() == low {
            return Ok(c.clone());
        }
    }
    Ok(String::new())
}

/// Python `Gateway.split_model` ⇒ `[课程, 上游模型]`。
pub fn split_model(
    model_str: &PyVal,
    tbl: &PyDict,
    codes: Option<&BTreeSet<String>>,
) -> Result<(String, String), CatalogPyError> {
    let raw = str_or(model_str);
    let mut parts: Vec<&str> = raw.split('/').filter(|p| !p.is_empty()).collect();
    if !parts.is_empty() {
        let h = parts[0].to_lowercase();
        if h == "polymas" || h == "polymas-openai" {
            parts = parts[1..].to_vec();
        }
    }
    if parts.len() == 1 {
        let key = parts[0].to_lowercase();
        if let Some(target) = tbl.get(&key) {
            let PyVal::Str(target_s) = target else {
                return Err(CatalogPyError::new(
                    "AttributeError",
                    format!("'{}' object has no attribute 'split'", py_type_name(target)),
                ));
            };
            parts = target_s.split('/').filter(|p| !p.is_empty()).collect();
        }
    }
    let mut up_model = String::new();
    if parts.len() >= 2 {
        let last = PyVal::Str(parts[parts.len() - 1].to_owned());
        let hit = match_model_code(&last, codes)?;
        if !hit.is_empty() {
            up_model = hit;
            parts.truncate(parts.len() - 1);
        }
    } else if parts.len() == 1 {
        let only = PyVal::Str(parts[0].to_owned());
        let hit = match_model_code(&only, codes)?;
        if !hit.is_empty() {
            up_model = hit;
            parts = Vec::new();
        }
    }
    Ok((parts.join("/"), up_model))
}

// ── 课程匹配 ────────────────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq)]
pub struct MatchResult {
    pub hit: Option<PyVal>,
    pub cid: String,
}

/// Python `Gateway.resolve` 的**匹配**部分（不含 target 构造）。
///
/// ⚠️ 顺序逐字一致：空课程取第一门 hikeAiCourse → courseId/全名精确 →
///    子串（双向）→ 字符覆盖率最高且 >= 0.6（严格大于才替换）。
pub fn resolve_match(course: &PyVal, cs: &PyVal) -> Result<MatchResult, CatalogPyError> {
    let list = py_iter(cs)?;
    if list.is_empty() {
        return Err(CatalogPyError::new(
            "RuntimeError",
            "拿不到课程列表（凭证可能已过期）。",
        ));
    }
    let mut hit: Option<PyVal> = None;
    if !truthy(course) {
        for c in &list {
            let d = dict_of(c)?;
            if py_eq(
                get_or_none(d, "courseType"),
                &PyVal::Str("hikeAiCourse".to_owned()),
            ) {
                hit = Some(c.clone());
                break;
            }
        }
    }
    if hit.is_none() {
        let course_str = str_of(course);
        for c in &list {
            let d = dict_of(c)?;
            if str_of(get_or_none(d, "courseId")) == course_str
                || py_eq(get_or_none(d, "courseName"), course)
            {
                hit = Some(c.clone());
                break;
            }
        }
    }
    if hit.is_none() && truthy(course) {
        let PyVal::Str(course_s) = course else {
            return Err(CatalogPyError::new(
                "TypeError",
                format!(
                    "'in <string>' requires string as left operand, not {}",
                    py_type_name(course)
                ),
            ));
        };
        for c in &list {
            let d = dict_of(c)?;
            let name = get_str_default(d, "courseName");
            if name.contains(course_s) || course_s.contains(&name) {
                hit = Some(c.clone());
                break;
            }
        }
    }
    if hit.is_none() && truthy(course) {
        let PyVal::Str(course_s) = course else {
            return Err(CatalogPyError::new(
                "TypeError",
                format!(
                    "'in <string>' requires string as left operand, not {}",
                    py_type_name(course)
                ),
            ));
        };
        let chars: HashSet<char> = course_s.chars().collect();
        let mut best: Option<PyVal> = None;
        let mut best_score = 0.0f64;
        for c in &list {
            let d = dict_of(c)?;
            let name = get_str_default(d, "courseName");
            if name.is_empty() {
                continue;
            }
            let mut common = 0usize;
            for ch in &chars {
                if name.contains(*ch) {
                    common += 1;
                }
            }
            let score = common as f64 / (chars.len().max(1) as f64);
            if score > best_score {
                best = Some(c.clone());
                best_score = score;
            }
        }
        if best_score >= 0.6 {
            hit = best;
        }
    }
    let cid = match &hit {
        None => str_of(course),
        Some(h) => str_of(py_index_key(dict_of(h)?, "courseId")?),
    };
    Ok(MatchResult { hit, cid })
}

// ── target 构造 ─────────────────────────────────────────────────────

/// Python 侧注入的上游操作（判据用桩，运行时接真上游）。
pub trait SelectIo {
    /// Python: `Upstream.agent_of_course(course_id)`
    fn agent_of_course(&self, cid: &str) -> PyVal;
    /// Python: `MapCourse.map_info(course_id)`（可能抛 NotImplemented / 上游错误）
    fn map_info(&self, cid: &str) -> Result<PyVal, CatalogPyError>;
    /// Python: `Upstream.models(app_code)`
    fn models(&self, app_code: &PyVal) -> PyVal;
}

/// Python `Gateway.resolve` ⇒ target dict。
///
/// ⚠️ `_agents` 缓存照搬：同一个 courseId 第二次进来**不再打上游**。
pub fn resolve_target(
    course: &PyVal,
    cs: &PyVal,
    agents: &mut BTreeMap<String, PyDict>,
    io: &dyn SelectIo,
) -> Result<PyDict, CatalogPyError> {
    let MatchResult { hit, cid } = resolve_match(course, cs)?;
    if let Some(cached) = agents.get(&cid) {
        return Ok(cached.clone());
    }
    let hd: Option<&PyDict> = match &hit {
        None => None,
        Some(h) => Some(dict_of(h)?),
    };

    if let Some(hd) = hd
        && py_eq(
            get_or_none(hd, "courseType"),
            &PyVal::Str("mapCourse".to_owned()),
        )
    {
        let m = io.map_info(&cid)?;
        let md = dict_of(&m)?;
        let mut info = PyDict::new();
        info.set("kind", PyVal::Str("mapCourse".to_owned()));
        info.set("courseId", PyVal::Str(cid.clone()));
        info.set("courseName", get_or_none(hd, "courseName").clone());
        info.set("classId", get_or_none(hd, "classId").clone());
        for k in [
            "mapUid",
            "scMapUid",
            "mapName",
            "mapCredit",
            "mapClassHour",
            "mapDesc",
        ] {
            info.set(k, get_or_none(md, k).clone());
        }
        agents.insert(cid, info.clone());
        return Ok(info);
    }

    if let Some(hd) = hd
        && py_eq(
            get_or_none(hd, "courseType"),
            &PyVal::Str("spocCourse".to_owned()),
        )
    {
        let mut info = PyDict::new();
        info.set("kind", PyVal::Str("spocCourse".to_owned()));
        info.set("courseId", PyVal::Str(cid.clone()));
        info.set("courseName", get_or_none(hd, "courseName").clone());
        info.set("linkUrl", get_or_none(hd, "linkUrl").clone());
        info.set(
            "note",
            PyVal::Str(
                "翻转课的 AI 在上游平台主站（wenda.upstream.example.com）那侧，\
                 polymas 云端没有它的 AI 学伴；本账号实测该课也没有\
                 配置 AI 助教（findRepresentative 返回空）⇒ 暂不可用"
                    .to_owned(),
            ),
        );
        agents.insert(cid, info.clone());
        return Ok(info);
    }

    let agent = io.agent_of_course(&cid);
    if !truthy(&agent) {
        return Err(CatalogPyError::new(
            "KeyError",
            format!("这门课没有 AI 学伴：{}", str_of(course)),
        ));
    }
    // ⚠️ Python 是 `agent["kind"] = ...`（**下标赋值**）⇒ 非 dict 抛 **TypeError**。
    let PyVal::Dict(mut ad) = agent else {
        return Err(CatalogPyError::new(
            "TypeError",
            format!(
                "'{}' object does not support item assignment",
                py_type_name(&agent)
            ),
        ));
    };
    ad.set("kind", PyVal::Str("hikeAiCourse".to_owned()));
    ad.set("courseId", PyVal::Str(cid.clone()));
    ad.set(
        "courseName",
        match hd {
            None => PyVal::None,
            Some(hd) => get_or_none(hd, "courseName").clone(),
        },
    );
    agents.insert(cid, ad.clone());
    Ok(ad)
}

// ── 探测装配 ────────────────────────────────────────────────────────

/// Python `Gateway.catalog` 的装配部分（不含锁 / TTL）。
///
/// ⚠️ 两处 try/except 照搬：codes 排序失败 ⇒ []；`build_combined_aliases` 抛 ⇒ {}；
///    courses 本身**原样**进结果。
pub fn catalog_assemble(courses: &PyVal, codes: Option<&[String]>, now: f64) -> PyDict {
    let sorted: Vec<String> = match codes {
        Some(c) => {
            let mut v = c.to_vec();
            v.sort();
            v
        }
        None => Vec::new(),
    };
    let codes_v = PyVal::List(sorted.iter().map(|s| PyVal::Str(s.clone())).collect());
    let aliases = build_combined_aliases(courses, &codes_v)
        .map(PyVal::Dict)
        .unwrap_or_else(|_| PyVal::Dict(PyDict::new()));
    let mut cat = PyDict::new();
    cat.set("aliases", aliases);
    cat.set("codes", codes_v);
    cat.set("courses", courses.clone());
    // ⚠️ TS 的 `at` 是 **number**（可以带小数）：整数不带小数点，小数用 float repr
    let at = if now.is_finite() && now.fract() == 0.0 && now.abs() < 9e15 {
        format!("{}", now as i64)
    } else {
        crate::protocol::pyjson::py_float_repr(now)
    };
    cat.set("at", PyVal::Num(PyNum::new(at)));
    cat
}

/// Python `Gateway.upstream_model_codes` ⇒ {并集, 每课映射}。
pub struct UpstreamCodes {
    /// 并集（**插入序**有意义：期望表按数组对拍）
    pub out: Vec<String>,
    /// ⚠️ **插入序**（TS 是 Map）⇒ 用 Vec，别用 BTreeMap（否则键会被排序）
    pub per: Vec<(String, Vec<String>)>,
}

pub fn upstream_model_codes(
    courses: &PyVal,
    io: &dyn SelectIo,
) -> Result<UpstreamCodes, CatalogPyError> {
    let mut out: Vec<String> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let mut per: Vec<(String, Vec<String>)> = Vec::new();
    for c in py_iter(courses)? {
        let d = dict_of(&c)?;
        if py_eq(
            get_or_none(d, "courseType"),
            &PyVal::Str("mapCourse".to_owned()),
        ) {
            continue;
        }
        let name = str_or(get_or_none(d, "courseName"));
        let agent = io.agent_of_course(&str_of(get_or_none(d, "courseId")));
        if !truthy(&agent) {
            continue;
        }
        let app_code = py_index_key(dict_of(&agent)?, "appCode")?;
        for m in py_iter(&io.models(app_code))? {
            let md = dict_of(&m)?;
            let code = get_or_none(md, "modelCode");
            if !truthy(code) {
                continue;
            }
            let s = str_of(code);
            if seen.insert(s.clone()) {
                out.push(s.clone());
            }
            if !name.is_empty() {
                match per.iter_mut().find(|(k, _)| *k == name) {
                    Some((_, arr)) => arr.push(s),
                    None => per.push((name.clone(), vec![s])),
                }
            }
        }
    }
    for (code, _) in KG_ASSISTANT_MODELS {
        if seen.insert((*code).to_owned()) {
            out.push((*code).to_owned());
        }
    }
    Ok(UpstreamCodes { out, per })
}

/// Python `Gateway.upstream_models`。
pub fn upstream_models(
    course: &PyVal,
    cs: &PyVal,
    agents: &mut BTreeMap<String, PyDict>,
    io: &dyn SelectIo,
) -> Result<Vec<PyVal>, CatalogPyError> {
    if truthy(course) {
        let target = resolve_target(course, cs, agents, io)?;
        if py_eq(
            get_or_none(&target, "kind"),
            &PyVal::Str("mapCourse".to_owned()),
        ) {
            return Ok(kg_assistant_models());
        }
        return py_iter(&io.models(py_index_key(&target, "appCode")?));
    }
    let mut out: Vec<PyVal> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    for c in py_iter(cs)? {
        let d = dict_of(&c)?;
        if py_eq(
            get_or_none(d, "courseType"),
            &PyVal::Str("mapCourse".to_owned()),
        ) {
            continue;
        }
        let agent = io.agent_of_course(&str_of(get_or_none(d, "courseId")));
        if !truthy(&agent) {
            continue;
        }
        let app_code = py_index_key(dict_of(&agent)?, "appCode")?;
        for m in py_iter(&io.models(app_code))? {
            let md = dict_of(&m)?;
            let code = get_or_none(md, "modelCode");
            if !truthy(code) {
                continue;
            }
            let already = match code {
                PyVal::Str(s) => {
                    if seen.contains(s) {
                        true
                    } else {
                        seen.insert(s.clone());
                        false
                    }
                }
                _ => false,
            };
            if !already {
                out.push(m);
            }
        }
    }
    for m in kg_assistant_models() {
        let PyVal::Dict(d) = &m else {
            continue;
        };
        let code = get_or_none(d, "modelCode");
        let already = match code {
            PyVal::Str(s) => {
                if seen.contains(s) {
                    true
                } else {
                    seen.insert(s.clone());
                    false
                }
            }
            _ => false,
        };
        if !already {
            out.push(m);
        }
    }
    Ok(out)
}

// 让 `PyNum` 的导入在参数类型里也显式可见（本模块多处构造数字）。
#[allow(dead_code)]
fn _num_ty(_: PyNum) {}
