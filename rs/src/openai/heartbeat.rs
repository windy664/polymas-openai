//! 静默期心跳（TS `src/openai/heartbeat.ts` / Python
//! `_with_heartbeat(gen, on_heartbeat, interval)`，第 2793~2842 行）。
//!
//! ⭐ 语义三条（判据逐条验）：
//!   ① `interval <= 0` ⇒ **原样迭代**、一个心跳都不插（也**不许碰队列**）
//!   ② `interval > 0` ⇒ **只在静默期**发心跳（拿到 item 就刷新 last；超时且
//!      `now - last >= interval` 才发）
//!   ③ 上游异常**原样抛出**（不许被心跳吞掉）
//!
//! ⚠️ 结构照搬 Python 的「生产者 + 队列 + 轮询」：生产者把 item / 异常 / eof 塞进队列，
//!    消费者 `q.get(timeout=poll)` ⇒ 拿到就产出 / 抛 / 收尾，超时（queue.Empty）就考虑发心跳。
//!    ⇒ 队列与时钟**都从外面注入**：判据用「脚本化队列 + 假时钟」驱动，不靠真 sleep 拖时间。
//!
//! ⚠️ Python 的两条分支（`for item in gen` 与队列轮询）在 Rust 里要靠**两种取数方式**表达，
//!    所以 `HbParts` 同时收 `direct`（直通）与 `queue`（轮询）两个闭包 —— 生产者一侧
//!    用 `Arc<Mutex<_>>` 之类共享同一个流即可；「`interval <= 0` 选哪条」由本模块决定，
//!    判据可以用「一碰就 panic 的 queue」证明直通分支真的没走队列。

use std::error::Error;

/// 上游错误：原样透传（Python 是直接 `raise exc`）。
pub type HbErr = Box<dyn Error + Send + Sync>;

/// 队列里的事件（Python 的 `("i", item)` / `("e", exc)` / `("eof", None)`）
#[derive(Debug)]
pub enum HbEvent<T> {
    Item(T),
    Err(HbErr),
    Eof,
}

/// 两种取数方式（生产者一侧共享同一个流）
pub struct HbParts<T> {
    /// 等价于 Python `for item in gen`：`None` ⇒ 迭代结束
    pub direct: Box<dyn FnMut() -> Result<Option<T>, HbErr>>,
    /// 等价于 Python `q.get(timeout=...)`：`None` ⇒ 超时（queue.Empty）
    pub queue: Box<dyn FnMut(f64) -> Option<HbEvent<T>>>,
}

/// 心跳包装器：每次 `next()` 取一个 item（期间可能触发若干次心跳）。
pub struct Heartbeat<T> {
    parts: HbParts<T>,
    on_heartbeat: Option<Box<dyn FnMut()>>,
    interval: f64,
    now: Box<dyn Fn() -> f64>,
    poll: f64,
    /// 上一次「有进展」的时刻。**惰性取**：`interval <= 0` 时一次都不调 `now()`
    /// （Python/TS 的直通分支在取时钟**之前**就 return 了，判据钉住了这个调用次数）。
    last: Option<f64>,
    done: bool,
}

impl<T> Heartbeat<T> {
    /// Python 默认 `poll=0.5`
    pub const DEFAULT_POLL: f64 = 0.5;

    pub fn new(
        parts: HbParts<T>,
        on_heartbeat: Option<Box<dyn FnMut()>>,
        interval: f64,
        now: Box<dyn Fn() -> f64>,
    ) -> Self {
        Self {
            parts,
            on_heartbeat,
            interval,
            now,
            poll: Self::DEFAULT_POLL,
            last: None,
            done: false,
        }
    }

    pub fn with_poll(mut self, poll: f64) -> Self {
        self.poll = poll;
        self
    }

    /// 下一个 item；`None` ⇒ 流结束。
    ///
    /// ⚠️ 不叫 `next`、也不实现 `Iterator`：Python 生成器会**抛异常**，
    ///    `Iterator<Item = T>` 表达不了 ⇒ 这里用 `Result<Option<T>, _>`。
    pub fn next_item(&mut self) -> Result<Option<T>, HbErr> {
        if self.done {
            return Ok(None);
        }
        // ① interval <= 0 ⇒ 原样迭代（不排队列、不发心跳）
        if self.interval <= 0.0 {
            match (self.parts.direct)() {
                Ok(Some(v)) => return Ok(Some(v)),
                Ok(None) => {
                    self.done = true;
                    return Ok(None);
                }
                Err(e) => {
                    // Python：异常从 for 循环里抛出去，生成器随即结束
                    self.done = true;
                    return Err(e);
                }
            }
        }
        // ② interval > 0 ⇒ 队列轮询 + 静默期心跳
        if self.last.is_none() {
            self.last = Some((self.now)());
        }
        loop {
            let last = self.last.expect("上面刚初始化过");
            let r = (self.parts.queue)(self.poll);
            match r {
                None => {
                    // ⭐ **静默期** ⇒ 续命客户端的读计时器
                    // ⚠️ 先算 due 再借用回调：反过来的话 `self.now` 与 `self.on_heartbeat`
                    //    会同时被借（一个不可变、一个可变），编译器不让过。
                    // ⚠️ `.is_some() &&` 不能省：Python/TS 是
                    //    `on_heartbeat is not None and now() - last >= interval`，
                    //    **短路** ⇒ 没有回调时连时钟都不许取（判据钉住了 now() 的调用次数）。
                    let due = self.on_heartbeat.is_some() && (self.now)() - last >= self.interval;
                    if due && let Some(cb) = self.on_heartbeat.as_mut() {
                        cb();
                        self.last = Some((self.now)());
                    }
                }
                Some(HbEvent::Item(v)) => {
                    self.last = Some((self.now)());
                    return Ok(Some(v));
                }
                Some(HbEvent::Err(e)) => {
                    self.done = true;
                    return Err(e);
                }
                Some(HbEvent::Eof) => {
                    self.done = true;
                    return Ok(None);
                }
            }
        }
    }
}

/// 一次性跑完（判据与不需要惰性的调用方用）。
pub fn collect_with_heartbeat<T>(
    parts: HbParts<T>,
    on_heartbeat: Option<Box<dyn FnMut()>>,
    interval: f64,
    now: Box<dyn Fn() -> f64>,
) -> Result<Vec<T>, HbErr> {
    let mut hb = Heartbeat::new(parts, on_heartbeat, interval, now);
    let mut out = Vec::new();
    while let Some(v) = hb.next_item()? {
        out.push(v);
    }
    Ok(out)
}
