//! 与 Python `json.dumps(obj, ensure_ascii=False[, indent=n])` 逐字节等价的序列化。
//!
//! TS 版（`src/openai/pydump.ts`）自带一套 pyQuoteStr / pyFloatRepr，是因为 JS 的
//! `JSON.stringify` 与 Python 差三处（分隔符空格、数字 repr、键序）。
//! **Rust 侧不重复实现**：`protocol::pyjson` 已经逐字对齐过（波次 2 的表 + 判据），
//! 这里只补 Python 独有的 `indent=` 分支，其余全部复用 ⇒ 结构上不可能出现两处漂移。
//!
//! ⚠️⚠️ 已知差异（有意为之，已记入文档）：Python 的 `json.dumps("\\ud800")` 会原样
//!   吐出孤立代理，紧接着的 `.encode()` 抛 UnicodeEncodeError ⇒ **帧根本产不出来**。
//!   Rust 的 `String` 装不下孤立代理 ⇒ 这一层不可能表达「静默产生坏字节」，
//!   `encode_utf8_strict` 因此是**不会失败**的。判据覆盖的是「合法字节逐字节相同」。

pub use crate::protocol::pyjson::{DumpError, py_dumps, py_float_repr, py_num_repr, py_quote};
use crate::protocol::pyjson::{PyVal, py_dumps as dumps};

/// Python `int(n)`：截断向零（不是 floor：`int(-1.9) == -1`）。
pub fn py_int_num(n: f64) -> i64 {
    n.trunc() as i64
}

/// Python `json.dumps(v, ensure_ascii=False, indent=indent)`
///
/// ⚠️ 与 `py_dumps` 的差别**只有**分隔符与换行：
///   · item_separator = `","`（后面跟换行 + 缩进），key_separator 仍是 `": "`
///   · **空 dict / 空 list 仍然是 `{}` / `[]`**（Python 不给空容器换行）
///   · 叶子值（标量）完全复用 `py_dumps`
pub fn py_dump_indent(v: &PyVal, indent: usize) -> Result<String, DumpError> {
    let mut out = String::new();
    dump_indent(v, indent, 0, &mut out)?;
    Ok(out)
}

fn dump_indent(v: &PyVal, indent: usize, depth: usize, out: &mut String) -> Result<(), DumpError> {
    match v {
        PyVal::Dict(d) => {
            if d.is_empty() {
                out.push_str("{}");
                return Ok(());
            }
            let pad = " ".repeat(indent * (depth + 1));
            let pad_end = " ".repeat(indent * depth);
            out.push_str("{\n");
            for (idx, (k, val)) in d.iter().enumerate() {
                if idx > 0 {
                    out.push_str(",\n");
                }
                out.push_str(&pad);
                out.push_str(&py_quote(k));
                out.push_str(": ");
                dump_indent(val, indent, depth + 1, out)?;
            }
            out.push('\n');
            out.push_str(&pad_end);
            out.push('}');
            Ok(())
        }
        PyVal::List(items) => {
            if items.is_empty() {
                out.push_str("[]");
                return Ok(());
            }
            let pad = " ".repeat(indent * (depth + 1));
            let pad_end = " ".repeat(indent * depth);
            out.push_str("[\n");
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push_str(",\n");
                }
                out.push_str(&pad);
                dump_indent(item, indent, depth + 1, out)?;
            }
            out.push('\n');
            out.push_str(&pad_end);
            out.push(']');
            Ok(())
        }
        leaf => {
            out.push_str(&dumps(leaf)?);
            Ok(())
        }
    }
}

/// Python `s.encode()`（utf-8，strict）。
///
/// Rust 的 `&str` 一定是合法 UTF-8 ⇒ 这一步不会失败（差异见模块注释）。
pub fn encode_utf8_strict(s: &str) -> Vec<u8> {
    s.as_bytes().to_vec()
}

/// Python `len(s.encode("utf-8"))`。
pub fn py_utf8_len(s: &str) -> usize {
    s.len()
}
