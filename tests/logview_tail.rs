//! 判据：`polymas log` 的尾部读取 / 流式读取（大 trace 文件不能整份进内存）。
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

use polymas::logview::{read_last_lines, stream_file};

static SEQ: AtomicU64 = AtomicU64::new(0);

fn tmp(name: &str, content: &[u8]) -> PathBuf {
    let d = std::env::temp_dir().join(format!(
        "polymas-tail-{}-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0),
        SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir_all(&d).unwrap();
    let p = d.join(name);
    std::fs::write(&p, content).unwrap();
    p
}

#[test]
fn returns_exactly_the_last_n_lines() {
    let p = tmp("a.jsonl", b"1\n2\n3\n4\n5\n");
    assert_eq!(read_last_lines(&p, 2), vec!["4", "5"]);
    assert_eq!(read_last_lines(&p, 99), vec!["1", "2", "3", "4", "5"]);
    assert!(read_last_lines(&p, 0).is_empty(), "n=0 不该返回任何行");
    let _ = std::fs::remove_dir_all(p.parent().unwrap());
}

#[test]
fn no_partial_first_line_when_reading_from_middle() {
    // 第一行故意比一个读块还长 ⇒ 从中间回退时必然读到半行，必须丢掉
    let big = format!("{}\n", "x".repeat(600 * 1024));
    let content = format!("{big}second\nthird\n");
    let p = tmp("big.jsonl", content.as_bytes());
    let got = read_last_lines(&p, 2);
    assert_eq!(got, vec!["second", "third"], "把一个半行当成记录了");
    let _ = std::fs::remove_dir_all(p.parent().unwrap());
}

#[test]
fn stream_file_visits_every_nonempty_line() {
    let p = tmp("s.jsonl", b"a\n\nb\nc\n");
    let mut seen = Vec::new();
    stream_file(&p, |l| seen.push(l.to_owned())).unwrap();
    assert_eq!(seen, vec!["a", "b", "c"]);
    let _ = std::fs::remove_dir_all(p.parent().unwrap());
}
