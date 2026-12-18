//! 文件尾部读取 / 跟随。

use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

pub(crate) struct Tail {
    pub(crate) f: std::fs::File,
    pub(crate) buf: Vec<u8>,
    pub(crate) pos: u64,
}

impl Tail {
    pub(crate) fn open(path: &Path) -> Result<Self, String> {
        let mut f =
            std::fs::File::open(path).map_err(|e| format!("打不开 {}：{e}", path.display()))?;
        let pos = f.seek(SeekFrom::Start(0)).map_err(|e| e.to_string())?;
        Ok(Self {
            f,
            buf: Vec::new(),
            pos,
        })
    }

    /// ⇒ 新读到的完整行（半行留在缓冲里）。
    pub(crate) fn poll(&mut self) -> Vec<String> {
        let mut chunk = Vec::new();
        if let Ok(n) = self.f.read_to_end(&mut chunk) {
            if n == 0 {
                return Vec::new();
            }
            self.pos += n as u64;
            self.buf.extend_from_slice(&chunk);
        }
        let mut lines = Vec::new();
        while let Some(idx) = self.buf.iter().position(|b| *b == b'\n') {
            let raw: Vec<u8> = self.buf.drain(..=idx).collect();
            let s = String::from_utf8_lossy(&raw).trim_end().to_owned();
            if !s.is_empty() {
                lines.push(s);
            }
        }
        lines
    }
}

/// 从文件尾部**倒着**读最后 `n` 行（大文件也不整份读；最多回退 64MB）。
pub fn read_last_lines(path: &Path, n: usize) -> Vec<String> {
    use std::io::Read as _;
    if n == 0 {
        return Vec::new();
    }
    let Ok(mut f) = std::fs::File::open(path) else {
        return Vec::new();
    };
    let Ok(size) = f.metadata().map(|m| m.len()) else {
        return Vec::new();
    };
    let mut buf: Vec<u8> = Vec::new();
    let mut pos = size;
    let mut newlines = 0usize;
    while pos > 0 && newlines <= n && buf.len() < 64 * 1024 * 1024 {
        let step = (256 * 1024).min(pos);
        pos -= step;
        if f.seek(SeekFrom::Start(pos)).is_err() {
            break;
        }
        let mut chunk = vec![0u8; step as usize];
        if f.read_exact(&mut chunk).is_err() {
            break;
        }
        newlines += chunk.iter().filter(|b| **b == b'\n').count();
        chunk.extend_from_slice(&buf);
        buf = chunk;
    }
    let text = String::from_utf8_lossy(&buf).into_owned();
    let mut lines: Vec<String> = text
        .split('\n')
        .map(str::trim_end)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect();
    // 读到的是文件中间 ⇒ 第一行可能是半行，丢掉
    if pos > 0 && !lines.is_empty() {
        lines.remove(0);
    }
    if lines.len() > n {
        lines.split_off(lines.len() - n)
    } else {
        lines
    }
}

/// 从头流式读（逐行回调），不把整个文件攒进内存。
pub fn stream_file<F: FnMut(&str)>(path: &Path, mut f: F) -> Result<(), String> {
    use std::io::{BufRead as _, BufReader};
    let file = std::fs::File::open(path).map_err(|e| format!("打不开 {}：{e}", path.display()))?;
    for line in BufReader::new(file).lines() {
        let line = line.map_err(|e| e.to_string())?;
        if !line.trim().is_empty() {
            f(&line);
        }
    }
    Ok(())
}
