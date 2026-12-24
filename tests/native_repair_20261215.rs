//! 判据：DSML **写坏形状**的兜底（2026-12-15 生产实证，客户端报 `Failed to parse arguments`）。
//!
//! 三个真实形状（全部来自生产 trace 的 answer 原文）：
//! ① 收尾丢了 `</`：`…>60000｜DSML｜>` ⇒ 以前值里混进 `｜DSML｜>`，整数参数变字符串 ⇒ 客户端解析失败；
//! ② 开标签丢了 `parameter name=`：`<｜DSML｜ command" string="true">` ⇒ 该参数整段丢失；
//! ③ 开标签写成闭合形状且带 `="名字"`：`</｜DSML｜ parameter="command">值</｜DSML｜>` ⇒ 整块丢弃。
//!
//! + 一条**安全网**：`string="false"` 的值不是合法 JSON、且 schema 要数字/布尔/数组/对象
//!   ⇒ 不派发（blocked），不许把字符串塞给客户端。
//!
//! ⚠️ 这些是 Rust 独有的加固（TS 侧没有），所以不放 `native_vectors.json`（那张表是对拍 TS 的）。

use polymas::envelope::native::extract_native_calls;
use polymas::envelope::tags::{Diag, tool_specs};
use polymas::protocol::pyjson::py_loads;

/// `｜DSML｜` = U+FF5C（官方 DSML 分隔符）
fn tag(name: &str) -> String {
    let b = '\u{ff5c}';
    match name {
        "" => format!("<{b}DSML{b}>"),
        "/" => format!("</{b}DSML{b}>"),
        s if s.starts_with('/') => format!("</{b}DSML{b} {}>", &s[1..]),
        s => format!("<{b}DSML{b} {s}>"),
    }
}

fn tools_json() -> &'static str {
    r#"[
      {"type":"function","function":{"name":"shell","parameters":{
        "type":"object",
        "properties":{
          "command":{"type":"string"},
          "timeout":{"type":"integer"},
          "description":{"type":"string"}
        },
        "required":["command"]}}},
      {"type":"function","function":{"name":"read","parameters":{
        "type":"object",
        "properties":{"target_file":{"type":"string"},"limit":{"type":"integer"}},
        "required":["target_file"]}}}
    ]"#
}

fn specs() -> polymas::envelope::tags::ToolSpecs {
    tool_specs(&py_loads(tools_json()).expect("tools"))
}

fn allowed() -> Vec<String> {
    vec!["shell".to_owned(), "read".to_owned()]
}

type Pairs = Vec<(String, String)>;

fn calls(text: &str) -> (Pairs, Pairs) {
    // 生产链路：先 repair（含「黏在值后面的残缺收尾」修复），再解析
    let repaired = polymas::envelope::repair::repair_answer(text, true);
    let mut diag = Diag::new();
    let got = extract_native_calls(&repaired.text, &allowed(), &specs(), &mut diag);
    (
        got.calls
            .iter()
            .map(|c| (c.name.clone(), c.args.clone()))
            .collect(),
        got.blocked
            .iter()
            .map(|b| (b.name.clone(), b.reason.clone()))
            .collect(),
    )
}

/// ① 收尾丢 `</`：值必须干净地变回整数
#[test]
fn glued_close_does_not_leak_into_value() {
    let b = '\u{ff5c}';
    let cmd =
        format!("<{b}DSML{b} parameter name=\"command\" string=\"true\">ls</{b}DSML{b} parameter>");
    let close = format!("<{b}DSML{b} parameter name=\"timeout\" string=\"false\">60000{b}DSML{b}>");
    let text = format!(
        "{calls}{inv}\n{cmd}{close}\n{nameless_close}\n{nameless_close}\n{calls_close}",
        calls = tag("calls"),
        inv = tag("invoke name=\"shell\""),
        nameless_close = tag("/"),
        calls_close = tag("/calls"),
    );
    let (cs, blocked) = calls(&text);
    assert!(blocked.is_empty(), "不该 blocked：{blocked:?}");
    assert_eq!(cs.len(), 1, "{cs:?}");
    assert_eq!(cs[0].0, "shell");
    assert_eq!(
        cs[0].1, r#"{"command": "ls", "timeout": 60000}"#,
        "timeout 被标签碎片污染了"
    );

    // 同一个病、带标签名的写法：`90000｜DSML｜parameter>`（`<` 与 `/` 一起丢了）
    let b = '\u{ff5c}';
    let text2 = format!(
        "{calls}{inv}\n<{b}DSML{b} parameter name=\"command\" string=\"true\">ls</{b}DSML{b} parameter>\n\
         <{b}DSML{b} parameter name=\"timeout\" string=\"false\">90000{b}DSML{b}parameter>{inv_close}{calls_close}",
        calls = tag("calls"),
        inv = tag("invoke name=\"shell\""),
        inv_close = tag("/invoke"),
        calls_close = tag("/calls"),
    );
    let (cs2, blocked2) = calls(&text2);
    assert!(blocked2.is_empty(), "不该 blocked：{blocked2:?}");
    assert_eq!(cs2.len(), 1, "{cs2:?}");
    assert_eq!(
        cs2[0].1, r#"{"command": "ls", "timeout": 90000}"#,
        "{cs2:?}"
    );
}

/// ② 开标签丢 `parameter name=`：名字后面直接跟引号
#[test]
fn malformed_open_tag_still_keeps_param() {
    let b = '\u{ff5c}';
    let text = format!(
        "{calls}{inv}\n<{b}DSML{b} command\" string=\"true\">echo hi</{b}DSML{b}>\n{calls_close}",
        calls = tag("calls"),
        inv = tag("invoke name=\"shell\""),
        calls_close = tag("/calls"),
    );
    let (cs, blocked) = calls(&text);
    assert!(blocked.is_empty(), "不该 blocked：{blocked:?}");
    assert_eq!(cs.len(), 1, "{cs:?}");
    assert_eq!(cs[0].1, r#"{"command": "echo hi"}"#, "{cs:?}");
}

/// ③ 开标签写成闭合形状 + `="名字"`（连 invoke 都没有）⇒ 按必填参数唯一匹配反推工具名
#[test]
fn close_shaped_open_with_attr_is_recognized() {
    let b = '\u{ff5c}';
    let text = format!(
        "</{b}DSML{b} parameter=\"command\">ls -la</{b}DSML{b}>\n{empty}\n{empty}",
        empty = tag(""),
    );
    let (cs, blocked) = calls(&text);
    assert!(blocked.is_empty(), "不该 blocked：{blocked:?}");
    assert_eq!(cs.len(), 1, "{cs:?}");
    assert_eq!(cs[0].0, "shell");
    assert_eq!(cs[0].1, r#"{"command": "ls -la"}"#, "{cs:?}");
}

/// ④ 安全网：整数参数的值不是 JSON ⇒ 不派发（不许把 `"60000垃圾"` 塞给客户端）
#[test]
fn bad_typed_value_is_blocked_not_dispatched() {
    let b = '\u{ff5c}';
    let text = format!(
        "{calls}{inv}\n<{b}DSML{b} parameter name=\"command\" string=\"true\">ls</{b}DSML{b} parameter>\n\
         <{b}DSML{b} parameter name=\"timeout\" string=\"false\">60000{x}</{b}DSML{b}>\n{inv_close}\n{calls_close}",
        calls = tag("calls"),
        inv = tag("invoke name=\"shell\""),
        inv_close = tag("/invoke"),
        calls_close = tag("/calls"),
        x = "垃圾",
    );
    let (cs, blocked) = calls(&text);
    assert!(cs.is_empty(), "不该派发半坏参数：{cs:?}");
    assert!(
        blocked.iter().any(|(_, r)| r == "native_bad_typed_value"),
        "blocked 原因不对：{blocked:?}"
    );
}
