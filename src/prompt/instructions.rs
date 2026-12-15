//! instructions —— 工具清单 + 输出格式协议（协议 v2：`<tool>` 标签 + 自由文本参数）。
//!
//! TS `src/prompt/instructions.ts`（193 行）的逐条移植。
//!
//! ⚠️ 语义坑（沿用）：
//! ① `desc[..MAX_DESC_CHARS]` 是**码点**切片
//! ② `params[..MAX_PARAMS_CHARS]` 同上
//! ③ `if params` 是 Python 真值（0 / "" / [] / {} / None 全 falsy）
//! ④ 各开关的组合顺序（`no_tools` 在 scaffold 关时整块清空）必须原样
//! ⑤ JSON / 围栏 / `<function=…>` 三套写法**全部退役**，只教标签块

use crate::config::{ConfigError, Env};
use crate::prompt::desc::{DESC_MIN_CHARS, compress_all, keep_trigger};
use crate::prompt::family::{ProtoFamily, family_skeleton};
use crate::prompt::schema::{compact_params, declared_tool_names, dump_params_fallback, tool_fn};
use crate::prompt::switches::{
    MAX_TOOLS, desc_budget, desc_compress_on, desc_keep_trigger_on, extra_prompt, max_desc_chars,
    max_params_chars, plan_ask_hint_on, soft_protocol_on, tool_example_fake_on, tool_need_hint_on,
    tool_order_head, tool_scaffold_on, tool_schema_raw_on, tool_wording_plain,
};
use crate::protocol::pyjson::{PyVal, py_dumps};
use crate::protocol::pystr::py_slice;

/// 一条渲染后的工具描述：`(名字, 描述文本, parameters)`。
#[derive(Debug, Clone, PartialEq)]
pub struct RenderedDesc {
    pub name: String,
    pub desc: String,
    pub params: PyVal,
}

/// `_render_descs` ⇒ `[(name, 描述文本, parameters)]`。
pub fn render_descs(env: &dyn Env, tools: &PyVal) -> Result<Vec<RenderedDesc>, ConfigError> {
    let mut items: Vec<RenderedDesc> = Vec::new();
    let src: &[PyVal] = match tools {
        PyVal::List(v) => &v[..v.len().min(MAX_TOOLS)],
        _ => &[],
    };
    for t in src {
        let f = tool_fn(t);
        let Some(PyVal::Str(name)) = f.get("name") else {
            continue;
        };
        if name.is_empty() {
            continue;
        }
        let desc = match f.get("description") {
            Some(PyVal::Str(d)) => d.clone(),
            _ => String::new(),
        };
        items.push(RenderedDesc {
            name: name.clone(),
            desc,
            params: f.get("parameters").cloned().unwrap_or(PyVal::None),
        });
    }
    if desc_compress_on(env) {
        let descs: Vec<String> = items.iter().map(|it| it.desc.clone()).collect();
        let mut outs = compress_all(&descs, desc_budget(env));
        // ⭐ 触发条件保底（缺省关 ⇒ 行为与现状逐字一致）
        if desc_keep_trigger_on(env) {
            outs = outs
                .iter()
                .enumerate()
                .map(|(i, o)| keep_trigger(&items[i].desc, o, DESC_MIN_CHARS))
                .collect();
        }
        for (i, it) in items.iter_mut().enumerate() {
            it.desc = outs.get(i).cloned().unwrap_or_default();
        }
    } else {
        let cap = max_desc_chars(env)?;
        for it in &mut items {
            it.desc = py_slice(&it.desc, 0, Some(cap));
        }
    }
    Ok(items)
}

/// `tool_instructions`：工具清单 + 输出格式协议（v2 标签协议）。
pub fn tool_instructions(
    env: &dyn Env,
    tools: &PyVal,
    family: ProtoFamily,
) -> Result<String, ConfigError> {
    let names = declared_tool_names(tools);
    if names.is_empty() {
        return Ok(String::new());
    }
    let mut lines: Vec<String> = Vec::new();
    let with_sem = desc_compress_on(env);
    for item in render_descs(env, tools)? {
        // ⭐ 不压缩模式下列出**原始 JSON Schema**（compactParams 只留「类型|描述」）
        let mut params_s = if tool_schema_raw_on(env) && matches!(item.params, PyVal::Dict(_)) {
            py_dumps(&item.params).unwrap_or_default()
        } else {
            compact_params(&item.params, with_sem)
        };
        if params_s.is_empty() {
            params_s = dump_params_fallback(&item.params);
        }
        lines.push(format!(
            "- {}: {} 参数={}\n",
            item.name,
            item.desc,
            py_slice(&params_s, 0, Some(max_params_chars(env)?))
        ));
    }
    let listing = lines.join("");

    // ⚠️ 措辞随协议位置变（head 时清单在下面）
    let head_mode = tool_order_head(env);
    let above = if head_mode {
        "下面清单里的"
    } else {
        "上面的"
    };
    let fmt = if head_mode { "上面" } else { "下面" };
    let mut no_tools: String = if tool_wording_plain(env) {
        format!(
            "ℹ️ {above}工具由**调用方**执行，你不要自己去执行它们。\n   你只管输出{fmt}格式的标签块，调用方会执行它并把结果回给你。\n"
        )
    } else if soft_protocol_on(env) {
        format!(
            "ℹ️ 你**没有**任何工具：不要自己去执行{above}那些工具。\n   工具由**调用方**执行 —— 你只管输出{fmt}格式的标签块，调用方会执行它并把结果回给你。\n"
        )
    } else {
        format!(
            "⚠️ 你**没有**任何工具，不要自己执行{above}工具，也不要因为「工具没有返回」而放弃或改为直接作答。\n   工具由**调用方**执行：你只管输出{fmt}格式的标签块，调用方会执行它并把结果回给你。\n"
        )
    };
    no_tools.push_str("   （不调工具时直接写回答正文。）\n");
    if !tool_scaffold_on(env) {
        no_tools = String::new();
    }

    // ⭐⭐ 协议 v2 骨架：标签信封 + 自由文本参数（零转义）
    let ex_name = if tool_example_fake_on(env) {
        "plus_one".to_owned()
    } else {
        names[0].clone()
    };
    let where_word = if head_mode { "下面" } else { "上面" };
    let ex_note = if tool_example_fake_on(env) {
        "示例（plus_one 只是例子，**不是**真实工具）：要给数字 5 加 1，就只输出下面这个标签块：\n"
    } else {
        "要调工具 ⇒ 只输出下面这个标签块（不要解释、不要加代码块、不要反问）：\n"
    };
    // ⭐ 协议「看模型下菜」：有官方依据的家族教它**自己的原生信封**
    let skeleton = match family_skeleton(
        family,
        &ex_name,
        where_word,
        crate::prompt::switches::kimi_xtml_teach_on(env),
    ) {
        Some(s) => s,
        None => format!(
            "## 输出格式\n{ex_note}<tool name=\"{ex_name}\">\n<arg name=\"number\">5</arg>\n</tool>\n· 工具的参数**不止一个**时，每个参数各写一个 <arg name=\"参数名\">值</arg>；\n· 工具**只有一个参数**时，可以**直接写内容**、不用 <arg>：\n<tool name=\"{ex_name}\">\n5\n</tool>\n· 参数值**照抄原文**：换行、引号、反斜杠都不用转义。\n· 要调工具 ⇒ 只输出同样形状的标签块（工具名换成{where_word}清单里的真实工具名）。\n· 不调工具 ⇒ **直接写回答正文**（不要写标签）。\n"
        ),
    };

    let mut hint = String::new();
    if tool_need_hint_on(env) && tool_scaffold_on(env) {
        let hint_strict = "⛔ **什么时候必须调工具**：\n   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py）；\n   · 或者答案必须**查看/打开/读取**某个东西才能知道。\n   ⇒ 这两种情况**一律先输出工具调用去读它**，**不许**直接写回答收尾。\n   ⇒ 尤其**不许**用「无法判断 / 信息不足 / 需要进一步查看 / 请提供文件内容」这类文案收尾 —— 那说明你**该去调工具**，而不是该放弃。\n";
        let hint_soft = "ℹ️ **要不要调工具**（两种都合法，**按需选一个**，不用反复权衡）：\n   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py），或答案必须**查看/打开/读取**某个东西才知道\n     ⇒ 发出工具调用去读它；\n   · 不需要看任何东西 ⇒ **直接给答案**。\n";
        hint = if soft_protocol_on(env) {
            hint_soft.to_owned()
        } else {
            hint_strict.to_owned()
        };
    }

    if plan_ask_hint_on(env) {
        let low: Vec<String> = names.iter().map(|n| n.to_lowercase()).collect();
        let has_todo = low.iter().any(|n| n == "todowrite");
        let has_ask = low.iter().any(|n| n == "question");
        if has_todo || has_ask {
            let mut pa: Vec<String> =
                vec!["ℹ️ **先规划、该问就问**（与上面的「要不要调工具」并列）：\n".to_owned()];
            if has_todo {
                pa.push(
                    "   · 任务有 **3 步以上**、或用户一次给了好几件事 ⇒ **先用 todowrite 把计划列出来**再动手；\n".to_owned(),
                );
            }
            if has_ask {
                pa.push(
                    "   · 信息缺了必须问用户、或要用户在几个方案里拍板 ⇒ **用 question 工具发问卷**，不要在正文里反问、也不要替用户猜；\n".to_owned(),
                );
            }
            pa.push("   · 单步小事、纯闲聊 ⇒ 两者都不用。\n".to_owned());
            let blk = pa.join("");
            hint = if hint.is_empty() {
                blk
            } else {
                format!("{hint}{blk}")
            };
        }
    }

    let extra = extra_prompt(env);
    if !extra.is_empty() {
        hint = if hint.is_empty() {
            format!("{extra}\n")
        } else {
            format!("{hint}\n{extra}\n")
        };
    }

    if head_mode {
        Ok(format!(
            "{skeleton}\n{no_tools}\n{hint}\n可用工具：\n{listing}"
        ))
    } else {
        Ok(format!(
            "可用工具：\n{listing}\n{no_tools}\n{hint}\n{skeleton}"
        ))
    }
}
