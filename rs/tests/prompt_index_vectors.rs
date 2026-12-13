//! 判据：`prompt` 门面（TS `src/prompt/index.ts`，8 行）的公开 API 必须可用且行为不变。
//!
//! 门面本身没有逻辑（纯 barrel），这里只钉住**三条独立已知值** + 平铺路径：
//! ⚠️ 期望值硬编码在判据里（纪律①：不从被测模块的常量取期望）。

use polymas::config::MapEnv;
use polymas::protocol::pyjson::{PyVal, py_loads};

// 全部通过**门面路径**（`polymas::prompt::…`）引用，验证 re-export 生效。
use polymas::prompt::pystr::py_str;
use polymas::prompt::{
    build_plain_question, clip_history, desc_budget, max_context_chars, text_of, tool_instructions,
};

#[test]
fn facade_reexports_still_work() {
    let env = MapEnv::new();
    // 1) switches 默认值（TS 缺省：200000 字 / 预算 4600）
    assert_eq!(max_context_chars(&env).unwrap(), 200000);
    assert_eq!(desc_budget(&env), 4600);
    // 2) history 的 textOf + clipHistory（缺省不裁剪）
    let msg = py_loads(r#"{"role":"user","content":"  hi  "}"#).unwrap();
    assert_eq!(text_of(&msg).unwrap(), "hi");
    let r = clip_history(&env, &["ab".to_owned(), "cd".to_owned()], 200000, None).unwrap();
    assert_eq!(r.head, vec!["ab", "cd"]);
    assert_eq!(r.omitted, 0);
    // 3) build 的 plain 装配（无历史 ⇒ 只有任务）
    let msgs = PyVal::List(vec![msg]);
    let out = build_plain_question(&env, &msgs, "任务", false, false).unwrap();
    assert_eq!(out, "当前任务：任务");
    // 4) instructions：空工具清单 ⇒ 空串
    assert_eq!(
        tool_instructions(
            &env,
            &PyVal::List(vec![]),
            polymas::prompt::family::ProtoFamily::Empty
        )
        .unwrap(),
        ""
    );
    // 5) pystr 模块别名（TS 把 pystr 放在 prompt 层）
    assert_eq!(py_str(&PyVal::Bool(true)), "True");
}
