//! 判据：Rust 的 prompt/switches 必须与 **TS 实现**（生产在跑的那份）逐字一致。
//!
//! 期望表由 `tools/gen_prompt_switches_vectors.mjs` 直接 import `src/prompt/switches.ts`
//! 产出 —— 算出来的就是生产行为，不是我读代码的理解。
//!
//! ⭐ 这一层的难点全在「口径不一致」，所以每组都要真跑：
//!   · `descCompressOn` **不 lower** ⇒ `"ON"` 不算开；
//!   · `toolNeedHintOn` / `toolScaffoldOn` 反向判定（缺省开）；
//!   · `toolSchemaRawOn` 缺省跟随 `descCompressOn` 的反面 ⇒ 必须两键交叉；
//!   · `retryMaxFirstMs` 用的是 **JS 的 `.trim()`**（BOM 削掉、NEL 不削）。
//!
//! ⚠️ 纪律①：本文件不引用 `switches.rs` 里的任何常量 ——
//!    env 名字、缺省值、臂序列全从表里读。表里没有的常量，
//!    用 `consts` 组单独对一遍（那组的期望值也是 TS 算的）。

use polymas::config::{ConfigError, Env, MapEnv};
use polymas::prompt::switches::{self, Arm, Tri};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_switches_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_switches_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

/// `null` ⇒ 变量**不存在**；`""` ⇒ 变量存在但为空串（这两者在 Python 侧不是一回事）。
fn env_of(name: &str, input: &Value) -> MapEnv {
    match input.as_str() {
        None => MapEnv::new(),
        Some(s) => MapEnv::new().with(name, s),
    }
}

fn pairs_env(pairs: &[(&str, &Value)]) -> MapEnv {
    let mut e = MapEnv::new();
    for (name, input) in pairs {
        if let Some(s) = input.as_str() {
            e = e.with(name, s);
        }
    }
    e
}

fn expect_num(v: &Value) -> f64 {
    if let Some(s) = v.as_str() {
        return match s {
            "NaN" => f64::NAN,
            "Infinity" => f64::INFINITY,
            "-Infinity" => f64::NEG_INFINITY,
            other => panic!("数值期望里出现未知字符串 {other:?}"),
        };
    }
    v.as_f64()
        .unwrap_or_else(|| panic!("数值期望不是数字：{v}"))
}

/// 返回 `None` 表示「抛错」（Python 的 `int()` / `float()` 失败）。
fn call_num(fname: &str, env: &dyn Env) -> Option<f64> {
    fn as_f64(r: Result<i64, ConfigError>) -> Option<f64> {
        r.ok().map(|v| v as f64)
    }
    match fname {
        "maxContextChars" => as_f64(switches::max_context_chars(env)),
        "contextHeadRatio" => switches::context_head_ratio(env).ok(),
        "maxDescChars" => as_f64(switches::max_desc_chars(env)),
        "maxParamsChars" => as_f64(switches::max_params_chars(env)),
        "descBudget" => Some(switches::desc_budget(env) as f64),
        "histToolChars" => as_f64(switches::hist_tool_chars(env)),
        "histCallArgsChars" => as_f64(switches::hist_call_args_chars(env)),
        "toolResultChars" => as_f64(switches::tool_result_chars(env)),
        other => panic!("期望表里有未知的数值函数 {other:?}"),
    }
}

fn call_bool(fname: &str, env: &dyn Env) -> bool {
    match fname {
        "toolFenceOn" => switches::tool_fence_on(env),
        "plainFinalOn" => switches::plain_final_on(env),
        "planAskHintOn" => switches::plan_ask_hint_on(env),
        "questRealUserOn" => switches::quest_real_user_on(env),
        "softProtocolOn" => switches::soft_protocol_on(env),
        "toolNeedHintOn" => switches::tool_need_hint_on(env),
        "toolScaffoldOn" => switches::tool_scaffold_on(env),
        "descCompressOn" => switches::desc_compress_on(env),
        "toolExampleFakeOn" => switches::tool_example_fake_on(env),
        "descKeepTriggerOn" => switches::desc_keep_trigger_on(env),
        "protoFenceOn" => switches::proto_fence_on(env),
        "toolOrderHead" => switches::tool_order_head(env),
        "toolBlockAtHead" => switches::tool_block_at_head(env),
        "toolWordingPlain" => switches::tool_wording_plain(env),
        other => panic!("期望表里有未知的布尔函数 {other:?}"),
    }
}

fn call_tri(fname: &str, env: &dyn Env) -> Tri {
    match fname {
        "kimiNativeHistoryModeOf" => switches::kimi_native_history_mode_of(env),
        "brokenRetryModeOf" => switches::broken_retry_mode_of(env),
        "protoRepairModeOf" => switches::proto_repair_mode_of(env),
        other => panic!("期望表里有未知的三态函数 {other:?}"),
    }
}

// ── 常量组 ──────────────────────────────────────────────────────────────

#[test]
fn consts_match_ts() {
    let t = table();
    let c = t["consts"].as_object().expect("consts 不是对象");
    assert_eq!(c.len(), 7, "常量条数变了（表被截断？）");
    let get_i = |k: &str| c[k].as_u64().unwrap_or_else(|| panic!("{k} 不是整数")) as usize;
    assert_eq!(get_i("MAX_TOOLS"), switches::MAX_TOOLS);
    assert_eq!(get_i("UNWRAP_DEPTH"), switches::UNWRAP_DEPTH);
    assert_eq!(get_i("MAX_ENUM_VALUES"), switches::MAX_ENUM_VALUES);
    assert_eq!(
        get_i("MAX_ENUM_VALUE_CHARS"),
        switches::MAX_ENUM_VALUE_CHARS
    );
    assert_eq!(
        c["DEFAULT_DESC_BUDGET"]
            .as_i64()
            .expect("DEFAULT_DESC_BUDGET"),
        switches::DEFAULT_DESC_BUDGET
    );
    assert_eq!(
        c["PROTOCOL_REQUIREMENT"]
            .as_str()
            .expect("PROTOCOL_REQUIREMENT"),
        switches::PROTOCOL_REQUIREMENT
    );
    assert_eq!(
        c["PROTOCOL_REQUIREMENT_PLAN"]
            .as_str()
            .expect("PROTOCOL_REQUIREMENT_PLAN"),
        switches::PROTOCOL_REQUIREMENT_PLAN
    );
}

// ── 数值组 ──────────────────────────────────────────────────────────────

#[test]
fn nums_match_ts() {
    let t = table();
    let rows = t["nums"].as_array().expect("nums 不是数组");
    assert!(
        rows.len() > 100,
        "数值组只有 {} 条（表被截断？）",
        rows.len()
    );

    let mut checked = 0;
    for row in rows {
        let fname = row["fn"].as_str().expect("fn");
        let name = row["env"].as_str().expect("env");
        let input = &row["input"];
        let env = env_of(name, input);

        let got = call_num(fname, &env);
        let label = format!("{fname}({name}={input})");

        if row.get("error").and_then(Value::as_bool) == Some(true) {
            assert!(got.is_none(), "{label} 应当抛错，实际给了 {got:?}");
        } else {
            let want = expect_num(&row["expect"]);
            let got = got.unwrap_or_else(|| panic!("{label} 不应当抛错，却抛了"));
            if want.is_nan() {
                assert!(got.is_nan(), "{label} 期望 NaN，实际 {got}");
            } else {
                assert_eq!(got, want, "{label}");
            }
        }
        checked += 1;
    }
    assert_eq!(checked, rows.len());
}

// ── 布尔组 ──────────────────────────────────────────────────────────────

#[test]
fn bools_match_ts() {
    let t = table();
    let rows = t["bools"].as_array().expect("bools 不是数组");
    assert!(
        rows.len() > 200,
        "布尔组只有 {} 条（表被截断？）",
        rows.len()
    );

    for row in rows {
        let fname = row["fn"].as_str().expect("fn");
        let name = row["env"].as_str().expect("env");
        let input = &row["input"];
        let want = row["expect"].as_bool().expect("expect 不是布尔");
        let env = env_of(name, input);
        assert_eq!(
            call_bool(fname, &env),
            want,
            "{fname}({name}={input}) 与 TS 不一致"
        );
    }
}

// ── toolSchemaRaw：两键交叉（缺省跟随 DESC_COMPRESS 的反面）─────────────

#[test]
fn schema_raw_follows_desc_compress() {
    let t = table();
    let rows = t["schemaRaw"].as_array().expect("schemaRaw 不是数组");
    assert_eq!(rows.len(), 36, "schemaRaw 组合数变了");

    let mut saw_default_follow = false;
    for row in rows {
        let raw = &row["raw"];
        let compress = &row["compress"];
        let want = row["expect"].as_bool().expect("expect 不是布尔");
        let env = pairs_env(&[
            ("POLYMAS_TOOL_SCHEMA_RAW", raw),
            ("POLYMAS_DESC_COMPRESS", compress),
        ]);
        assert_eq!(
            switches::tool_schema_raw_on(&env),
            want,
            "toolSchemaRawOn(raw={raw}, compress={compress}) 与 TS 不一致"
        );
        // 至少有一条是「raw 为空、compress 为空 ⇒ 缺省 true」的跟随样本
        if raw.is_null() && compress.is_null() && want {
            saw_default_follow = true;
        }
    }
    assert!(saw_default_follow, "缺省跟随样本缺失（表被改过？）");
}

// ── 字符串组（只 strip，不 lower、不当开关）─────────────────────────────

#[test]
fn extra_prompt_matches_ts() {
    let t = table();
    let rows = t["strings"].as_array().expect("strings 不是数组");
    assert_eq!(rows.len(), 8, "strings 条数变了");

    for row in rows {
        let name = row["env"].as_str().expect("env");
        let input = &row["input"];
        let want = row["expect"].as_str().expect("expect 不是字符串");
        let env = env_of(name, input);
        assert_eq!(
            switches::extra_prompt(&env),
            want,
            "extraPrompt({name}={input}) 与 TS 不一致"
        );
    }
}

// ── 三态组 ──────────────────────────────────────────────────────────────

#[test]
fn tri_modes_match_ts() {
    let t = table();
    let rows = t["tris"].as_array().expect("tris 不是数组");
    assert!(rows.len() > 30, "三态组只有 {} 条", rows.len());

    for row in rows {
        let fname = row["fn"].as_str().expect("fn");
        let name = row["env"].as_str().expect("env");
        let input = &row["input"];
        let want = row["mode"].as_str().expect("mode");
        let env = env_of(name, input);
        assert_eq!(
            call_tri(fname, &env).as_str(),
            want,
            "{fname}({name}={input}) 与 TS 不一致"
        );
    }
}

#[test]
fn kimi_xtml_teach_matches_ts() {
    let t = table();
    let rows = t["xtml"].as_array().expect("xtml 不是数组");
    assert_eq!(rows.len(), 13, "xtml 条数变了");

    for row in rows {
        let input = &row["input"];
        let want = row["expect"].as_bool().expect("expect 不是布尔");
        let env = env_of("POLYMAS_KIMI_XTML_TEACH", input);
        assert_eq!(
            switches::kimi_xtml_teach_on(&env),
            want,
            "kimiXtmlTeachOn({input}) 与 TS 不一致（ab 不该算开）"
        );
    }
}

// ── 臂交替：第一次取 a，之后 a/b 交替 ───────────────────────────────────

#[test]
fn ab_arms_walk_a_then_b() {
    let t = table();
    let walks = t["armWalks"].as_object().expect("armWalks 不是对象");

    let want: Vec<&str> = walks["kimi"]
        .as_array()
        .expect("kimi")
        .iter()
        .map(|v| v.as_str().expect("臂名"))
        .collect();
    assert_eq!(want.len(), 6, "臂序列长度变了");
    assert_eq!(want[0], "a", "第一次必须取 a（TS 是先 a 后 b）");

    // 三个计数器各自独立 ⇒ 三组都从 a 起。
    let env = MapEnv::new().with("POLYMAS_KIMI_NATIVE_HISTORY", "ab");
    let got: Vec<&str> = (0..want.len())
        .map(|_| switches::kimi_native_history_arm(&env).as_str())
        .collect();
    assert_eq!(got, want, "kimi 臂序列与 TS 不一致");

    let want_retry: Vec<&str> = walks["retry"]
        .as_array()
        .expect("retry")
        .iter()
        .map(|v| v.as_str().expect("臂名"))
        .collect();
    let env = MapEnv::new().with("POLYMAS_BROKEN_RETRY", "ab");
    let got: Vec<&str> = (0..want_retry.len())
        .map(|_| switches::broken_retry_arm(&env).as_str())
        .collect();
    assert_eq!(got, want_retry, "retry 臂序列与 TS 不一致");

    let want_repair: Vec<&str> = walks["repair"]
        .as_array()
        .expect("repair")
        .iter()
        .map(|v| v.as_str().expect("臂名"))
        .collect();
    let env = MapEnv::new().with("POLYMAS_PROTO_REPAIR", "ab");
    let got: Vec<&str> = (0..want_repair.len())
        .map(|_| switches::proto_repair_arm(&env).as_str())
        .collect();
    assert_eq!(got, want_repair, "repair 臂序列与 TS 不一致");

    // 非 ab 模式不该动计数器：on ⇒ Arm::On，off ⇒ Arm::Off
    let on = MapEnv::new().with("POLYMAS_BROKEN_RETRY", "on");
    assert_eq!(switches::broken_retry_arm(&on), Arm::On);
    let off = MapEnv::new().with("POLYMAS_BROKEN_RETRY", "off");
    assert_eq!(switches::broken_retry_arm(&off), Arm::Off);
}

// ── retryMaxFirstMs：JS 的 trim 与 Python 的 strip 在这里分叉 ────────────

#[test]
fn retry_max_first_ms_uses_js_trim() {
    let t = table();
    let rows = t["retry"].as_array().expect("retry 不是数组");
    assert_eq!(rows.len(), 15, "retry 条数变了");

    for row in rows {
        let input = &row["input"];
        let want = row["expect"].as_i64().expect("expect 不是整数");
        let env = env_of("POLYMAS_RETRY_MAX_FIRST_MS", input);
        assert_eq!(
            switches::retry_max_first_ms(&env),
            want,
            "retryMaxFirstMs({input}) 与 TS 不一致"
        );
    }

    // 把两侧都点名钉死（表里最关键的四条）。
    // ⚠️ 这里**两层的 strip 是串联的**：先 JS 的 trim()，再 pyIntStrict 内部的 pyStrip()。
    //    ⇒ BOM 只有 JS 削（区分 js_trim 有没有用），NEL 只有 Python 削（两侧都白削一次，
    //    所以 NEL 对「有没有 js_trim」不敏感 —— 别把它当区分项）。
    let bom = MapEnv::new().with("POLYMAS_RETRY_MAX_FIRST_MS", "\u{feff}5000");
    assert_eq!(
        switches::retry_max_first_ms(&bom),
        5000,
        "BOM 是 JS 的空白 ⇒ JS 削掉后剩 \"5000\"（若改用 py_strip 会 300000）"
    );
    let nel = MapEnv::new().with("POLYMAS_RETRY_MAX_FIRST_MS", "\u{85}5000");
    assert_eq!(
        switches::retry_max_first_ms(&nel),
        5000,
        "NEL 不是 JS 的空白，但 pyIntStrict 内部还做一次 Python strip ⇒ 仍解析成 5000"
    );
    let nel_only = MapEnv::new().with("POLYMAS_RETRY_MAX_FIRST_MS", "\u{85}");
    assert_eq!(
        switches::retry_max_first_ms(&nel_only),
        300_000,
        "只有 NEL：JS 不削 ⇒ 非空 ⇒ 进 pyIntStrict ⇒ 削完为空 ⇒ 抛 ⇒ 缺省"
    );
    let bom_only = MapEnv::new().with("POLYMAS_RETRY_MAX_FIRST_MS", "\u{feff}");
    assert_eq!(
        switches::retry_max_first_ms(&bom_only),
        300_000,
        "只有 BOM：JS 削 ⇒ 空串 ⇒ 短路走缺省（连 int() 都不试）"
    );
}
