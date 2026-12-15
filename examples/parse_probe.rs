//! 一次性诊断：把上游原文喂给网关解析器，打印它**实际要派发**的工具调用。
//!
//! 用法：`cargo run --release --example parse_probe -- <answer.txt> <tool1,tool2,...>`
//! 目的：客户端报「Failed to parse arguments」时，先确认坏在解析层还是上游原文。
use polymas::protocol::index::JsonDiag;
use polymas::protocol::index::{ParseOutcome, parse_agent_reply_safe};
use polymas::protocol::pyjson::py_loads;
use polymas::protocol::tags::tool_specs;

fn main() {
    let path = std::env::args().nth(1).expect("answer.txt");
    let tools: Vec<String> = std::env::args()
        .nth(2)
        .unwrap_or_default()
        .split(',')
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect();
    let text = std::fs::read_to_string(&path).expect("read");
    // 可选第 3 参：客户端 tools JSON（生产判据必须带 schema）
    let specs = std::env::args().nth(3).map(|p| {
        let raw = std::fs::read_to_string(&p).expect("tools json");
        tool_specs(&py_loads(&raw).expect("tools json 解析"))
    });
    let mut diag = JsonDiag::new();
    let out = parse_agent_reply_safe(&text, &tools, &mut diag, specs.as_ref(), true);
    println!("kind={} diag={:?}", out.kind(), diag.0);
    match out {
        ParseOutcome::Calls(cs) => {
            for c in cs {
                println!("CALL {} args={}", c.name, c.args);
            }
        }
        ParseOutcome::Text(t) => {
            println!(
                "TEXT len={} head={:?}",
                t.chars().count(),
                t.chars().take(120).collect::<String>()
            );
        }
    }
}
