//! 判据：Kimi K3/K3.1 的 XTML **与官方 `encoding_k3.py` 对齐**。
//!
//! 官方源（2026-12-15 拉取，`moonshotai/Kimi-K3.1-Pro/encoding_k3.py`）：
//! - 标签：`<|open|>TAG attrs<|sep|>` / `<|close|>TAG<|sep|>`
//! - 属性：` key="值"`，值里 `&`→`&amp;`、`"`→`&quot;`
//! - `call` 属性顺序 = `tool`,`index`，`index` 从 **1** 起
//! - `argument` 属性顺序 = `key`,`type`；`type` ∈ string/number/boolean/object/array/null
//! - **string 的值原样写（不转义）；其余类型写 JSON 字面量**
//! - 也允许整块 `<|open|>json type="object"<|sep|>{…}<|close|>json<|sep|>`
//!
//! ⚠️ 我们曾把数字样例教成 `type="string"`（即 `5` 被当字符串）—— 客户端会因类型不符
//! 报 `Failed to parse arguments`。这两条判据就是钉死「教法」和「解析」都不许回退。

use polymas::envelope::native::extract_native_calls;
use polymas::envelope::tags::{Diag, tool_specs};
use polymas::models::ModelProfile;
use polymas::models::kimi::Kimi;
use polymas::protocol::pyjson::{PyVal, py_loads};

fn tools() -> &'static str {
    r#"[
      {"type":"function","function":{"name":"python","parameters":{
        "type":"object",
        "properties":{"code":{"type":"string"},"opts":{"type":"object"},"n":{"type":"number"}},
        "required":["code"]}}}
    ]"#
}

/// 教给模型的骨架必须符合官方类型规则（否则模型会把数字写成字符串）
#[test]
fn taught_skeleton_uses_official_types() {
    let s = Kimi
        .skeleton("python", "下面", true)
        .expect("kimi 教学开关打开时应有骨架");
    assert!(
        s.contains("call tool=\"python\" index=\"1\""),
        "属性顺序/起始 index 不对：{s}"
    );
    assert!(
        s.contains("argument key=\"n\" type=\"number\"<|sep|>5"),
        "数字参数必须教成 type=number：{s}"
    );
    assert!(
        !s.contains("key=\"number\" type=\"string\""),
        "旧的错误样例（数字教成字符串）回退了：{s}"
    );
    for t in ["string", "number", "boolean", "object", "array", "null"] {
        assert!(s.contains(t), "缺少类型 {t}：{s}");
    }
    assert!(
        s.contains("argument key=\"参数名\" type=\"类型\""),
        "参数说明必须写「type=类型」而不是一律 string：{s}"
    );
    assert!(s.contains("`index` 从 1 递增"), "{s}");
}

fn calls(text: &str) -> Vec<(String, String)> {
    let tools = py_loads(tools()).expect("tools");
    let specs = tool_specs(&tools);
    let mut diag = Diag::new();
    extract_native_calls(text, &["python".to_owned()], &specs, &mut diag)
        .calls
        .into_iter()
        .map(|c| (c.name, c.args))
        .collect()
}

/// 官方样例（含 response 前置、string/object 两种参数）必须解析成**正确类型**
#[test]
fn official_sample_parses_with_correct_types() {
    let text = concat!(
        "<|open|>response<|sep|>好的<|close|>response<|sep|>",
        "<|open|>tools<|sep|>",
        "<|open|>call tool=\"python\" index=\"1\"<|sep|>",
        "<|open|>argument key=\"code\" type=\"string\"<|sep|>print(1)<|close|>argument<|sep|>",
        "<|open|>argument key=\"opts\" type=\"object\"<|sep|>{\"a\":1}<|close|>argument<|sep|>",
        "<|open|>argument key=\"n\" type=\"number\"<|sep|>5<|close|>argument<|sep|>",
        "<|close|>call<|sep|>",
        "<|close|>tools<|sep|>",
    );
    let cs = calls(text);
    assert_eq!(cs.len(), 1, "{cs:?}");
    assert_eq!(cs[0].0, "python");
    assert_eq!(
        cs[0].1, r#"{"code": "print(1)", "opts": {"a": 1}, "n": 5}"#,
        "类型没按 type 还原：{}",
        cs[0].1
    );
}

/// `type` 与 schema 冲突且值不是 JSON ⇒ 必须拦截（不许派发半坏参数）
#[test]
fn typed_value_not_json_is_blocked() {
    let text = concat!(
        "<|open|>tools<|sep|>",
        "<|open|>call tool=\"python\" index=\"1\"<|sep|>",
        "<|open|>argument key=\"code\" type=\"string\"<|sep|>x<|close|>argument<|sep|>",
        "<|open|>argument key=\"n\" type=\"number\"<|sep|>不是数字<|close|>argument<|sep|>",
        "<|close|>call<|sep|>",
        "<|close|>tools<|sep|>",
    );
    let tools = py_loads(tools()).expect("tools");
    let specs = tool_specs(&tools);
    let mut diag = Diag::new();
    let got = extract_native_calls(text, &["python".to_owned()], &specs, &mut diag);
    assert!(got.calls.is_empty(), "不该派发：{:?}", got.calls);
    assert!(
        got.blocked
            .iter()
            .any(|b| b.reason == "native_bad_typed_value"),
        "{:?}",
        got.blocked
    );
}

/// `json` 块（官方对「整体参数就是一个 JSON 对象」的写法）也要认
#[test]
fn official_json_block_is_supported() {
    let text = concat!(
        "<|open|>tools<|sep|>",
        "<|open|>call tool=\"python\" index=\"1\"<|sep|>",
        "<|open|>json type=\"object\"<|sep|>{\"code\":\"x\"}<|close|>json<|sep|>",
        "<|close|>call<|sep|>",
        "<|close|>tools<|sep|>",
    );
    let cs = calls(text);
    assert_eq!(cs.len(), 1, "{cs:?}");
    assert_eq!(cs[0].1, r#"{"code": "x"}"#, "{}", cs[0].1);
    // 顺带确认 PyVal 不是 None（防空调用）
    let v = py_loads(&cs[0].1).expect("args json");
    assert!(matches!(v, PyVal::Dict(_)));
}
