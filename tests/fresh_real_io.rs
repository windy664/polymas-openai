//! 判据：自愈定时器的「源码新鲜度」必须看得见 Rust 源码。
//!
//! 2026-12-18 事故：`walk` 只认 `.ts` ⇒ Rust 仓库里 `source_newest` 恒为空
//! ⇒ `/health` 永远报 `code_fresh=true` ⇒ 自愈定时器在迁移后再没重启过。
use polymas::runtime::fresh::{FreshIo, RealFreshIo};

static SEQ: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

fn tmpdir() -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "polymas-fresh-{}-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0),
        SEQ.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
    ));
    std::fs::create_dir_all(dir.join("server")).unwrap();
    dir
}

#[test]
fn lists_rust_sources_not_just_ts() {
    let dir = tmpdir();
    std::fs::write(dir.join("main.rs"), "fn main() {}\n").unwrap();
    std::fs::write(dir.join("server").join("chat.rs"), "// x\n").unwrap();
    std::fs::write(dir.join("legacy.ts"), "// x\n").unwrap();
    std::fs::write(dir.join("README.md"), "x\n").unwrap();
    let io = RealFreshIo::new(dir.to_string_lossy().into_owned());
    let rows = io.list_ts(&io.src_dir());
    let _ = std::fs::remove_dir_all(&dir);
    assert!(rows.contains(&"main.rs".to_owned()), "漏了 .rs：{rows:?}");
    assert!(
        rows.contains(&"server/chat.rs".to_owned()),
        "漏了嵌套 .rs：{rows:?}"
    );
    assert!(
        rows.contains(&"legacy.ts".to_owned()),
        "不该丢 .ts 兼容：{rows:?}"
    );
    assert!(
        !rows.iter().any(|r| r.ends_with(".md")),
        "非源码被计入：{rows:?}"
    );
}

#[test]
fn newest_and_stale_use_rust_sources() {
    use polymas::runtime::fresh::{Freshness, freshness};
    // 复用真实目录：只要 src/ 里有 .rs，source_newest 必须 > 0
    let io = RealFreshIo::new(
        std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("src")
            .to_string_lossy()
            .into_owned(),
    );
    let f: Freshness = freshness(&io);
    assert!(
        f.source_newest > 0.0,
        "Rust 源码没被看见 ⇒ /health 永远 fresh（自愈失效）"
    );
    assert!(!f.source_newest_iso.is_empty());
}
