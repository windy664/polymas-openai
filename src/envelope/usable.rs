//! usable —— 派发前判「这个工具调用能不能用」（纯函数）。
//!
//! ⭐ 为什么单独一层：解析器**成功**派发的调用里仍有一部分是不可用的 ——
//! 必填参数缺键或值为空（`{"path": ""}` 的 write）。这类调用派给客户端只会换来一次
//! 工具报错；用户的要求是「实在用不了就上游重发一次」⇒ 这里只负责**判定**。
//!
//! ⚠️ 判定口径（只按实证，别扩大）：
//! - 只看工具声明里的 **required**（缺键 / null / 空串 ⇒ 不可用）
//! - 参数 JSON 解析不出来 ⇒ **不判**（那是解析层的职责）
//! - 工具没声明 required ⇒ 一律可用（宁可放过，不可误判）

use super::tags::{Call, ToolSpecs};
use crate::protocol::pyjson::{PyVal, py_loads};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unusable {
    /// 在 calls 里的下标
    pub idx: usize,
    pub name: String,
    /// required 里**根本没出现**的参数名
    pub missing: Vec<String>,
    /// required 里出现了但值为 null / 空串的参数名
    pub empty: Vec<String>,
}

fn blank(s: &str) -> bool {
    s.trim().is_empty()
}

/// 逐个调用判可用性；返回所有不可用的（空 = 全部可用）。
pub fn unusable_calls(calls: &[Call], specs: &ToolSpecs) -> Vec<Unusable> {
    let mut out = Vec::new();
    for (i, call) in calls.iter().enumerate() {
        let Some(spec) = specs.get(&call.name) else {
            continue;
        };
        if spec.required.is_empty() {
            continue; // 没声明 required ⇒ 一律可用
        }
        let parsed = match py_loads(&call.args) {
            Ok(v) => v,
            Err(_) => continue, // ⛔ 解析不出来不判（不是本模块职责）
        };
        let PyVal::Dict(d) = parsed else {
            continue;
        };
        let mut missing: Vec<String> = Vec::new();
        let mut empty: Vec<String> = Vec::new();
        for k in &spec.required {
            match d.get(k) {
                None => missing.push(k.clone()),
                Some(PyVal::None) => empty.push(k.clone()),
                Some(PyVal::Str(s)) if blank(s) => empty.push(k.clone()),
                Some(_) => {}
            }
        }
        if !missing.is_empty() || !empty.is_empty() {
            out.push(Unusable {
                idx: i,
                name: call.name.clone(),
                missing,
                empty,
            });
        }
    }
    out
}
