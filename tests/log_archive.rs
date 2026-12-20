//! 判据：日志按天 gzip 归档（2026-12-18）。
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use polymas::log::rotate::{compress_archive, prune_archives, rename_if_old};

static SEQ: AtomicU64 = AtomicU64::new(0);

fn tmpdir() -> PathBuf {
    // ⚠️ 只用 pid+nanos 会撞：并行测试可能拿到同一纳秒（粗时钟），
    // 谁先 remove_dir_all 谁就把对方的目录删了（CI 实红过一次）。
    let d = std::env::temp_dir().join(format!(
        "polymas-archive-{}-{}-{}",
        std::process::id(),
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0),
        SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir_all(&d).unwrap();
    d
}

fn set_mtime(path: &std::path::Path, t: SystemTime) {
    let f = std::fs::OpenOptions::new().write(true).open(path).unwrap();
    f.set_modified(t).unwrap();
}

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs_f64()
}

#[test]
fn same_day_is_not_archived() {
    let d = tmpdir();
    let p = d.join("requests.jsonl");
    std::fs::write(&p, b"x\n").unwrap();
    set_mtime(&p, SystemTime::now());
    let out = rename_if_old(p.to_str().unwrap(), now());
    assert!(out.is_none(), "同一天的文件被归档了：{out:?}");
    assert!(p.exists());
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn yesterday_is_renamed_then_gzipped() {
    let d = tmpdir();
    let p = d.join("requests.jsonl");
    std::fs::write(&p, b"hello\n").unwrap();
    let yesterday = SystemTime::now() - Duration::from_secs(86_400 + 3_600);
    set_mtime(&p, yesterday);

    let renamed = rename_if_old(p.to_str().unwrap(), now()).expect("昨天必须归档");
    assert!(!p.exists(), "原文件还在（会继续被追加到旧文件里）");
    assert!(renamed.starts_with(p.to_str().unwrap()));
    let tail = renamed.rsplit('.').next().unwrap();
    assert!(
        tail.len() == 10 && tail.as_bytes()[4] == b'-',
        "归档名里没有 YYYY-MM-DD：{renamed}"
    );

    compress_archive(&renamed, 14);
    assert!(!std::path::Path::new(&renamed).exists(), "压缩后未删原文件");
    let gz = format!("{renamed}.gz");
    let bytes = std::fs::read(&gz).expect("gz 不存在");
    assert_eq!(&bytes[..2], &[0x1f, 0x8b], "不是 gzip 魔数");
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn pruning_keeps_the_newest_n() {
    let d = tmpdir();
    let base = d.join("trace.jsonl");
    std::fs::write(&base, b"").unwrap();
    for day in ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"] {
        std::fs::write(d.join(format!("trace.jsonl.{day}.gz")), b"x").unwrap();
    }
    prune_archives(base.to_str().unwrap(), 2);
    let mut left: Vec<String> = std::fs::read_dir(&d)
        .unwrap()
        .flatten()
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .filter(|n| n.ends_with(".gz"))
        .collect();
    left.sort();
    assert_eq!(
        left,
        vec!["trace.jsonl.2026-12-03.gz", "trace.jsonl.2026-12-04.gz"],
        "保留的不是最新两份"
    );
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn collision_gets_a_suffix_instead_of_overwriting() {
    let d = tmpdir();
    let p = d.join("a.jsonl");
    std::fs::write(&p, b"new\n").unwrap();
    set_mtime(&p, SystemTime::now() - Duration::from_secs(90_000));
    let first = rename_if_old(p.to_str().unwrap(), now()).unwrap();
    assert!(std::path::Path::new(&first).exists());

    // 同名归档已存在 ⇒ 第二次必须换名字，不能覆盖
    std::fs::write(&p, b"new2\n").unwrap();
    set_mtime(&p, SystemTime::now() - Duration::from_secs(90_000));
    let second = rename_if_old(p.to_str().unwrap(), now()).unwrap();
    assert_ne!(first, second, "同名归档被覆盖了");
    assert!(std::path::Path::new(&second).exists());
    let _ = std::fs::remove_dir_all(&d);
}
