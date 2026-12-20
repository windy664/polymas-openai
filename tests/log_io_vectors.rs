//! 判据：Rust 的日志**落盘**层必须与 **TS 实现**（生产在跑的那份）逐字节一致。
//!
//! 期望表由 `tools/gen_log_io_vectors.mjs` 用 TS 实现产出：每个场景 = 一串 steps
//! ⇒ 最终「虚拟文件系统快照」（路径 → hex）+ sink 行（hex）。
//!
//! ⭐ 三个让这件事可测的约定：
//!   ① **不 chdir**：所有路径都拼成绝对路径（临时目录前缀），判据之间互不干扰
//!   ② **冻结时钟**：`now` 由表给；`hms` 用固定偏移算完，再把产物里的它替换成 `@HMS@`
//!      ⇒ 期望表里不出现任何与时区相关的字节
//!   ③ **额外文件也算错**：不只比对表里列的文件，还比对目录里**没有多出**文件
//!
//! ⚠️ 期望值不共表（纪律①）：本文件不引用 `dump.rs` / `rotate.rs` 里的任何常量，
//!    路径、上限、保留份数全从表的 steps 里读。

use polymas::log::dump::{DumpFields, DumpOpts, dump_response};
use polymas::log::format::py_strftime_hms;
use polymas::log::paths::Env;
use polymas::log::rotate::rotate;
use polymas::log::sha256::sha256_hex16;
use polymas::log::write::{LogCtx, append, event, incoming};
use polymas::protocol::pyjson::{PyDict, PyVal, py_loads};
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

const TABLE: &str = "tools/fixtures/log_io_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_log_io_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn to_hex(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push_str(&format!("{b:02x}"));
    }
    s
}

fn from_hex(s: &str) -> Vec<u8> {
    assert!(s.len().is_multiple_of(2), "hex 长度必须是偶数：{}", s.len());
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).expect("hex 里有非法字符"))
        .collect()
}

fn pyv(c: &Value) -> PyVal {
    py_loads(c.as_str().expect("期望表里的值必须是字符串")).expect("表里的值应当能 py_loads")
}

fn as_dict(v: PyVal) -> PyDict {
    match v {
        PyVal::Dict(d) => d,
        other => panic!("这一步需要 dict，实际是 {other:?}"),
    }
}

/// 递归收集目录下的文件（相对路径 → hex）
fn snapshot(root: &Path) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let entries = match std::fs::read_dir(&dir) {
            Ok(e) => e,
            Err(_) => continue,
        };
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_dir() {
                stack.push(p);
            } else {
                let rel = p
                    .strip_prefix(root)
                    .expect("路径一定在 root 下")
                    .to_string_lossy()
                    // Windows 的 `to_string_lossy` 带反斜杠 ⇒ 期望表里是 `/`（逐字节对拍）
                    .replace('\\', "/");
                out.insert(rel, to_hex(&std::fs::read(&p).expect("读文件失败")));
            }
        }
    }
    out
}

/// 临时目录（不用外部 crate：pid + 场景 id 已足够唯一）
fn make_dir(id: &str) -> PathBuf {
    let safe: String = id
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
        .collect();
    let dir = std::env::temp_dir().join(format!("polymas-io-{}-{safe}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).expect("建临时目录失败");
    dir
}

const PATH_ENVS: [&str; 3] = [
    "POLYMAS_LOG_FILE",
    "POLYMAS_REQLOG_FILE",
    "POLYMAS_DUMP_FILE",
];

fn env_of(v: &Value, dir: &Path) -> Env {
    let mut env = Env::new();
    let Some(o) = v.as_object() else {
        return env;
    };
    for (k, val) in o {
        let mut s = val.as_str().expect("env 值必须是字符串").to_owned();
        // 路径类环境变量：相对路径拼成绝对（判据不 chdir）
        if PATH_ENVS.contains(&k.as_str()) && !matches!(s.as_str(), "off" | "none" | "-" | "") {
            s = dir.join(&s).to_string_lossy().into_owned();
        }
        env.insert(k.clone(), s);
    }
    env
}

#[test]
fn io_scenarios_match_ts() {
    let t = table();
    let now = t["meta"]["now"].as_f64().expect("meta.now 必须是数字");
    // 偏移取 0：产物里的 hms 随后会被替换成 @HMS@，取哪个偏移都不影响对拍
    let hms = py_strftime_hms(now, 0);

    let scenarios = t["scenarios"].as_array().expect("scenarios 必须是数组");
    assert!(!scenarios.is_empty(), "期望表里没有场景");

    let mut checked = 0usize;
    for sc in scenarios {
        let id = sc["id"].as_str().unwrap();
        let dir = make_dir(id);
        let env = env_of(&sc["env"], &dir);
        let mut sink: Vec<String> = Vec::new();

        for step in sc["steps"].as_array().unwrap() {
            let kind = step["kind"].as_str().unwrap();
            match kind {
                "seed" => {
                    let p = dir.join(step["path"].as_str().unwrap());
                    if let Some(parent) = p.parent() {
                        std::fs::create_dir_all(parent).unwrap();
                    }
                    let size = step["size"].as_u64().unwrap() as usize;
                    std::fs::write(&p, vec![0x41u8; size]).unwrap();
                }
                "append" => {
                    let p = dir.join(step["path"].as_str().unwrap());
                    append(&p.to_string_lossy(), &as_dict(pyv(&step["rec"])));
                }
                "event" => {
                    let name = step["name"].as_str().unwrap();
                    let fields = match step.get("fields") {
                        Some(f) if !f.is_null() => Some(as_dict(pyv(f))),
                        _ => None,
                    };
                    let ctx = LogCtx {
                        env: &env,
                        now,
                        hms: &hms,
                    };
                    let mut cb = |line: &str| sink.push(line.to_owned());
                    event(&ctx, name, fields.as_ref(), Some(&mut cb))
                        .unwrap_or_else(|e| panic!("{id} 的 event 失败：{e}"));
                }
                "incoming" => {
                    let ctx = LogCtx {
                        env: &env,
                        now,
                        hms: &hms,
                    };
                    let body = step.get("body").filter(|v| !v.is_null()).map(pyv);
                    let extra = match step.get("extra") {
                        Some(x) if !x.is_null() && x.as_str() != Some("null") => {
                            Some(as_dict(pyv(x)))
                        }
                        _ => None,
                    };
                    incoming(&ctx, body.as_ref(), extra.as_ref());
                }
                "dump" => {
                    let f = &step["fields"];
                    let fields = DumpFields {
                        model: f["model"].as_str().map(str::to_owned),
                        course: f["course"].as_str().map(str::to_owned),
                        stream: f["stream"].as_u64().unwrap_or(0) as u8,
                        status: f["status"].as_i64().unwrap_or(0),
                        content_type: f["contentType"].as_str().map(str::to_owned),
                    };
                    let body = from_hex(step["body_hex"].as_str().unwrap());
                    let opts = DumpOpts { env: &env, now };
                    let mut cb = |line: &str| sink.push(line.to_owned());
                    dump_response(&fields, &body, &opts, Some(&mut cb));
                }
                "rotate" => {
                    let p = dir.join(step["path"].as_str().unwrap());
                    rotate(
                        &p.to_string_lossy(),
                        step["max"].as_u64().unwrap(),
                        step["keep"].as_u64().unwrap() as u32,
                    );
                }
                other => panic!("{id}：未知的 step kind {other}"),
            }
        }

        // ── 文件系统快照 ──
        let want: BTreeMap<String, String> = sc["fs"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        let got = snapshot(&dir);

        assert_eq!(
            got.keys().collect::<Vec<_>>(),
            want.keys().collect::<Vec<_>>(),
            "{id}：文件集合不一致（多出或少了文件）"
        );
        for (path, want_hex) in &want {
            assert_eq!(
                &got[path],
                want_hex,
                "{id}：{path} 的内容与 TS 不一致\n实际文本：{}\n期望文本：{}",
                String::from_utf8_lossy(&from_hex(&got[path])),
                String::from_utf8_lossy(&from_hex(want_hex))
            );
        }

        // ── sink 行（hms 归一化后逐字节比）──
        let want_lines: Vec<String> = sc["sink_lines_hex"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap().to_owned())
            .collect();
        let got_lines: Vec<String> = sink
            .iter()
            .map(|l| to_hex(l.replace(&hms, "@HMS@").as_bytes()))
            .collect();
        assert_eq!(
            got_lines.len(),
            want_lines.len(),
            "{id}：sink 行数不一致\n实际：{sink:?}"
        );
        for (g, w) in got_lines.iter().zip(&want_lines) {
            assert_eq!(
                g,
                w,
                "{id}：sink 行不一致\n实际文本：{}\n期望文本：{}",
                String::from_utf8_lossy(&from_hex(g)),
                String::from_utf8_lossy(&from_hex(w))
            );
        }

        let _ = std::fs::remove_dir_all(&dir);
        checked += 1;
    }

    assert_eq!(
        checked,
        t["meta"]["scenarios"].as_u64().unwrap() as usize,
        "跑过的场景数与 meta 不符"
    );
}

/// SHA-256 的判据：期望值来自 **Node 的 crypto**（与 Rust 实现无关）
#[test]
fn sha256_matches_node_crypto() {
    let t = table();
    let vecs = t["sha256"].as_array().expect("sha256 必须是数组");
    assert!(vecs.len() >= 6, "向量太少");
    for v in vecs {
        let input = from_hex(v["input_hex"].as_str().unwrap());
        let want = v["expect_hex16"].as_str().unwrap();
        assert_eq!(
            sha256_hex16(&input),
            want,
            "输入 {} 的 sha256 前 16 位不对",
            String::from_utf8_lossy(&input)
        );
    }
}
