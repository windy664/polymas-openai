//! 判据：Rust 的 `runtime/fresh` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_runtime_fresh_vectors.mjs` 直接 import `src/fresh.ts` 产出
//!（生成时 `TZ=UTC`；判据用 `iso_local_with_offset(ts, 0)` 对拍，不依赖宿主机时区）。

use polymas::runtime::fresh::{
    FreshIo, TOLERANCE, freshness, iso_local_with_offset, process_start_time, source_times,
};
use serde_json::Value;

const TABLE: &str = "tools/fixtures/runtime_fresh_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_runtime_fresh_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

struct StubIo {
    now: f64,
    uptime: f64,
    dir: String,
    files: Vec<String>,
    mtimes: std::collections::BTreeMap<String, f64>,
}

impl StubIo {
    fn of(cfg: &Value) -> Self {
        let files = cfg["files"]
            .as_array()
            .map(|a| a.iter().map(|x| x.as_str().unwrap().to_owned()).collect())
            .unwrap_or_default();
        let mut mtimes = std::collections::BTreeMap::new();
        if let Some(m) = cfg["mtimes"].as_object() {
            for (k, v) in m {
                mtimes.insert(k.clone(), v.as_f64().unwrap());
            }
        }
        Self {
            now: cfg["now"].as_f64().unwrap_or(1000.0),
            uptime: if cfg["upThrow"].as_bool().unwrap_or(false) {
                f64::NAN
            } else if cfg["uptime"].as_str() == Some("Infinity") {
                f64::INFINITY
            } else {
                cfg["uptime"].as_f64().unwrap_or(100.0)
            },
            dir: cfg["dir"].as_str().unwrap_or("/src").to_owned(),
            files,
            mtimes,
        }
    }
}

impl FreshIo for StubIo {
    fn now(&self) -> f64 {
        self.now
    }
    fn uptime(&self) -> f64 {
        self.uptime
    }
    fn src_dir(&self) -> String {
        self.dir.clone()
    }
    fn list_ts(&self, _dir: &str) -> Vec<String> {
        self.files.clone()
    }
    fn mtime(&self, rel: &str) -> Option<f64> {
        self.mtimes.get(rel).copied()
    }
    fn utc_offset(&self) -> Option<i64> {
        Some(0)
    }
}

#[test]
fn helpers_match_ts() {
    let t = table();
    assert_eq!(TOLERANCE, t["tolerance"].as_f64().unwrap());
    for c in arr(&t, "iso") {
        assert_eq!(
            iso_local_with_offset(c["ts"].as_f64().unwrap(), 0),
            c["expect"].as_str().unwrap(),
            "{}",
            c["ts"]
        );
    }
    for c in arr(&t, "starts") {
        let io = StubIo::of(&c["cfg"]);
        assert_eq!(
            process_start_time(&io),
            c["expect"].as_f64().unwrap(),
            "{}",
            c["cfg"]
        );
    }
    for c in arr(&t, "times") {
        let io = StubIo::of(&c["cfg"]);
        let got: Vec<(f64, String)> = source_times(&io);
        let want: Vec<(f64, String)> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| {
                let a = p.as_array().unwrap();
                (a[0].as_f64().unwrap(), a[1].as_str().unwrap().to_owned())
            })
            .collect();
        assert_eq!(got, want, "{}", c["cfg"]);
    }
}

#[test]
fn fresh_matches_ts() {
    let t = table();
    for c in arr(&t, "fresh") {
        let io = StubIo::of(&c["cfg"]);
        let got = freshness(&io);
        let w = &c["expect"];
        assert_eq!(
            got.started_at,
            w["started_at"].as_f64().unwrap(),
            "{}",
            c["label"]
        );
        assert_eq!(
            got.started_at_iso,
            w["started_at_iso"].as_str().unwrap(),
            "{}",
            c["label"]
        );
        assert_eq!(
            got.source_newest,
            w["source_newest"].as_f64().unwrap(),
            "{}",
            c["label"]
        );
        assert_eq!(
            got.source_newest_iso,
            w["source_newest_iso"].as_str().unwrap(),
            "{}",
            c["label"]
        );
        let want_newest: Vec<&str> = w["source_newest_files"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(got.source_newest_files, want_newest, "{}", c["label"]);
        let want_stale: Vec<&str> = w["stale_files"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(got.stale_files, want_stale, "{}", c["label"]);
        assert_eq!(got.fresh, w["fresh"].as_bool(), "{}", c["label"]);
    }
}

#[test]
fn real_io_lists_ts_files() {
    let dir = std::env::temp_dir().join(format!(
        "polymas-fresh-real-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0)
    ));
    let dir = dir.to_str().unwrap();
    let _ = std::fs::remove_dir_all(dir);
    std::fs::create_dir_all(format!("{dir}/sub")).unwrap();
    std::fs::write(format!("{dir}/a.ts"), "x").unwrap();
    std::fs::write(format!("{dir}/sub/b.ts"), "x").unwrap();
    std::fs::write(format!("{dir}/.hidden.ts"), "x").unwrap();
    std::fs::write(format!("{dir}/c.txt"), "x").unwrap();
    let io = polymas::runtime::fresh::RealFreshIo::new(dir);
    assert_eq!(io.list_ts(dir), vec!["a.ts", "sub/b.ts"]);
    assert!(io.mtime("a.ts").is_some());
    assert!(io.mtime("missing.ts").is_none());
    assert!(io.src_dir() == dir);
    let _ = std::fs::remove_dir_all(dir);
}
