//! `polymas log` —— 网关日志查看器（Rust 版，替代 `tools/watch_log.py` 的主视图）。
//!
//! ⭐ 为什么放进二进制（2026-12-18 用户要求）：
//!   网关是 Rust，日志也是它自己写的；看日志却要另跑一个 Python 脚本
//!   ⇒ 「里面到底有没有 CLI」说不清。现在 `polymas log` 就是那个 CLI。
//!
//! 用法：
//!   polymas log                      # 跟随（默认），等价 tail -f + 渲染
//!   polymas log --once --last 20     # 只看最后 20 条
//!   polymas log --errors             # 只看失败的
//!   polymas log --trace              # 看上游全文（入站/提问/思考/答复/空答复留痕）
//!   polymas log --color always       # 强制上色（管道里也能看）
//!
//! ⚠️ 只读 JSONL，不碰网关状态（与 `watch_log.py` 完全同源、可互换）。

use std::io::Write;

/// 输出一行；**忽略 EPIPE**（`polymas log | head` 关管道时不许 panic）。
fn emit(s: &str) {
    let mut out = std::io::stdout().lock();
    let _ = out.write_all(s.as_bytes());
    let _ = out.write_all(b"\n");
    let _ = out.flush();
}
use std::path::PathBuf;

use crate::protocol::pyjson::{PyVal, py_loads};
mod args;
pub use args::*;
mod paint;
pub use paint::*;
mod render;
pub use render::*;
mod tail;
pub use tail::*;

fn file_for(o: &Opts) -> PathBuf {
    match &o.trace {
        Some(d) => d.join("upstream.jsonl"),
        None => o.log.clone(),
    }
}

fn wants(o: &Opts, v: &PyVal) -> bool {
    if o.trace.is_some() {
        return true;
    }
    if o.errors && i_of(v, "ok") != 0 {
        return false;
    }
    level_match(v, &o.levels, o.slow_ms)
}

fn show(o: &Opts, p: &Painter, line: &str) {
    let Ok(v) = py_loads(line) else {
        return;
    };
    if !wants(o, &v) {
        return;
    }
    let out = if o.trace.is_some() {
        render_trace(&v, p, o.full)
    } else {
        render_line(&v, p)
    };
    if !out.is_empty() {
        emit(&out);
    }
}

fn legend(p: &Painter) -> String {
    p.c(
        "# ⚙工具 ⓘ游标 ⇄接管 ⚠协议 ✂截断 ~宽松JSON ｜ ✓成功 ⚠可解释 ✗真失败 ｜ 耗时 绿<30s 黄<60s 红≥60s ｜ --level error|warn|slow|tools",
        "90",
    )
}

/// CLI 入口：⇒ 退出码。
pub fn run(args: &[String]) -> i32 {
    // Windows：打开 UTF-8 代码页 + ANSI 转义（重定向时是无操作）。
    crate::sys::init_console();
    let o = match parse(args) {
        Ok(o) => o,
        Err(e) if e.is_empty() => {
            {
                let mut o = std::io::stdout().lock();
                let _ = o.write_all(USAGE.as_bytes());
                let _ = o.flush();
            }
            return 0;
        }
        Err(e) => {
            eprintln!("{e}");
            {
                let mut o = std::io::stdout().lock();
                let _ = o.write_all(USAGE.as_bytes());
                let _ = o.flush();
            }
            return 2;
        }
    };
    let p = Painter {
        on: color_on(o.color),
    };
    let path = file_for(&o);
    if let Some(dir) = &o.trace {
        emit(&format!(
            "# {}   （Ctrl-C 退出）",
            dir.join("upstream.jsonl").display()
        ));
    } else {
        emit(&header(&p));
        emit(&legend(&p));
    }
    let _ = std::io::stdout().flush();

    // ⭐ 2026-12-18（用户实测「--trace 像是没反应」）：
    //   trace 文件 160MB+，旧实现**先整份读进内存再打印** ⇒ 几秒无输出。
    //   现在按模式分流：
    //   · 跟随且没给 --last ⇒ **一行历史都不读**，直接从 EOF 开始（= tail -f）；
    //   · 给了 --last ⇒ 从文件**尾部倒着**只读够 N 行；
    //   · --once 且没给 --last ⇒ 从头**流式**打印（边读边出，不攒内存）。
    if o.last > 0 {
        for line in read_last_lines(&path, o.last) {
            show(&o, &p, &line);
        }
    } else if o.once {
        match stream_file(&path, |line| {
            show(&o, &p, line);
            let _ = std::io::stdout().flush();
        }) {
            Ok(()) => {}
            Err(e) => {
                eprintln!("{e}");
                return 1;
            }
        }
        return 0;
    }
    if o.once {
        return 0;
    }
    let mut tail = match Tail::open(&path) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("{e}");
            return 1;
        }
    };
    loop {
        for line in tail.poll() {
            show(&o, &p, &line);
        }
        let _ = std::io::stdout().flush();
        std::thread::sleep(std::time::Duration::from_millis(300));
    }
}
