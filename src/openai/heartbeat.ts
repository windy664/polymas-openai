// heartbeat.ts —— Python _with_heartbeat(gen, on_heartbeat, interval) 的语义移植
// （polymas_openai.py 第 2793~2842 行）
//
// ⭐ 语义三条（判据逐条验）：
//   ① interval <= 0 ⇒ **原样迭代**、一个心跳都不插
//   ② interval > 0 ⇒ **只在静默期**发心跳（拿到 item 就刷新 last；Empty 且 elapsed >= interval 才发）
//   ③ 上游异常**原样抛出**（不许被心跳吞掉）
//
// ⚠️ 结构照搬 Python 的「生产者 + 队列 + 轮询」：
//   生产者把 ("i", item) / ("e", exc) / ("eof", None) 塞进队列；
//   消费者 q.get(timeout=poll) ⇒ 拿到就 yield / 抛 / 收尾；超时（Empty）就考虑发心跳。
//   ⇒ 队列与时钟**可注入**：判据用「脚本化队列 + 假时钟」驱动，**不靠真 sleep 拖时间**。
export type HbKind<T> = { k: "i"; v: T } | { k: "e"; v: unknown } | { k: "eof" };

export interface HbQueue<T> {
  /** 队列自己负责把 gen 拉进来（生产环境用异步泵；判据用脚本化假队列） */
  put(x: HbKind<T>): void;
  /** Python q.get(timeout=...)：超时返回 null（等价于 queue.Empty） */
  get(timeoutSec: number): Promise<HbKind<T> | null>;
}

export interface HbDeps<T> {
  queue?: HbQueue<T>;
  now?: () => number;
  /** Python 写死 0.5 */
  poll?: number;
}

/** 生产环境用的队列：异步泵 + 定时器（等价于 Python 的 daemon 线程 + queue.Queue） */
export class PumpQueue<T> implements HbQueue<T> {
  private buf: HbKind<T>[] = [];
  private waiters: ((x: HbKind<T> | null) => void)[] = [];
  private timers: ReturnType<typeof setTimeout>[] = [];
  private done = false;

  constructor(gen: AsyncIterable<T> | Iterable<T>) {
    void (async () => {
      try {
        for await (const it of gen as AsyncIterable<T>) this.put({ k: "i", v: it });
      } catch (e) {
        // ⚠️ Python: except Exception ⇒ q.put(("e", e))，**然后照样 put eof**
        this.put({ k: "e", v: e });
      }
      this.put({ k: "eof" });
    })();
  }

  put(x: HbKind<T>): void {
    const w = this.waiters.shift();
    if (w) w(x);
    else this.buf.push(x);
  }

  get(timeoutSec: number): Promise<HbKind<T> | null> {
    const x = this.buf.shift();
    if (x !== undefined) return Promise.resolve(x);
    if (this.done) return Promise.resolve(null);
    return new Promise((resolve) => {
      const t = setTimeout(() => {
        const i = this.waiters.indexOf(resolve);
        if (i >= 0) this.waiters.splice(i, 1);
        resolve(null);
      }, timeoutSec * 1000);
      this.timers.push(t);
      this.waiters.push((v) => {
        clearTimeout(t);
        resolve(v);
      });
    });
  }
}

/**
 * Python _with_heartbeat 的等价物（async generator）。
 *
 * @param gen        上游产出（可异步）
 * @param onHeartbeat 心跳回调；null ⇒ 不发（Python: on_heartbeat is not None）
 * @param interval   <= 0 ⇒ 原样迭代
 */
export async function* withHeartbeat<T>(
  gen: AsyncIterable<T> | Iterable<T>,
  onHeartbeat: (() => void) | null,
  interval: number,
  deps: HbDeps<T> = {},
): AsyncGenerator<T> {
  if (interval <= 0) {
    for await (const item of gen as AsyncIterable<T>) yield item;
    return;
  }
  const q = deps.queue ?? new PumpQueue<T>(gen);
  const now = deps.now ?? (() => Date.now() / 1000);
  const poll = deps.poll ?? 0.5;
  let last = now();
  for (;;) {
    const r = await q.get(poll);
    if (r === null) {
      // ⭐ **静默期** ⇒ 续命客户端的读计时器
      if (onHeartbeat !== null && now() - last >= interval) {
        onHeartbeat();
        last = now();
      }
      continue;
    }
    if (r.k === "i") {
      yield r.v;
      last = now();
    } else if (r.k === "e") {
      throw r.v; // ⚠️ 原样抛出
    } else {
      return;
    }
  }
}
