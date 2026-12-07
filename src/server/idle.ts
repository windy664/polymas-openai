// idle.ts —— 空闲清历史（2026-12-07 用户拍板）
//
// ⭐ 需求：网关**空闲 15 分钟**后，下一轮要把历史对话清掉 ——
//    ① 不把历史渲染进发给上游的 question（只发最后一条 user）；
//    ② 同时给上游打 cleanTime（重置上游平台侧会话）。
//    空闲按**会话指纹**各自计时：课程 + 模型 + 首条 user 消息的哈希
//    （同一会话跨轮指纹不变；opencode / mcode 两个客户端互不影响）。
//
// ⚠️ 网关本身不存对话：历史每轮由客户端带进来 ⇒ 「清历史」只影响**那一轮**发给上游的内容，
//    客户端自己的历史不受影响。
//
// ⚠️ 首次见到的指纹**不清**（没有「上次时间」可判，且网关重启后不该打断进行中的会话）。
// ⚠️ 开关：POLYMAS_IDLE_RESET_MINUTES（缺省 0 = 关；单位分钟）。
import { createHash } from "node:crypto";

export function idleResetMinutesOf(env: Record<string, string | undefined>): number {
  const raw = env["POLYMAS_IDLE_RESET_MINUTES"];
  if (raw === undefined || raw === null) return 0;
  const s = String(raw).trim();
  if (!/^\d+$/.test(s)) return 0; // 非法值一律关（不许因为写错就乱清历史）
  const n = Number(s);
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : 0;
}

/** 会话指纹：课程 + 模型 + 首条 user 文本 ⇒ 16 位十六进制 */
export function sessionKeyOf(course: string, model: string, firstUserText: string): string {
  const h = createHash("sha1");
  h.update(String(course === undefined || course === null ? "" : course));
  h.update("\u0000");
  h.update(String(model === undefined || model === null ? "" : model));
  h.update("\u0000");
  h.update(String(firstUserText === undefined || firstUserText === null ? "" : firstUserText));
  return h.digest("hex").slice(0, 16);
}

export interface IdleStore {
  lastSeen: Map<string, number>;
}

export function newIdleStore(): IdleStore {
  return { lastSeen: new Map<string, number>() };
}

/** 进程内单例（网关重启即丢 ⇒ 重启后第一轮按「首次」处理，不清历史） */
export const idleStore: IdleStore = newIdleStore();

export interface IdleDecision {
  /** 这一轮是否清历史 */
  reset: boolean;
  /** 距上次同指纹请求的秒数；首次 = null */
  gapSec: number | null;
  firstSeen: boolean;
}

const PRUNE_AT = 512;
const PRUNE_OLDER_THAN_SEC = 86400;

/**
 * 判定并**总是**更新该指纹的 lastSeen。
 * @param nowSec  当前时间（秒）
 * @param minutes 空闲阈值（0 = 关）
 */
export function decideIdleReset(
  store: IdleStore,
  key: string,
  nowSec: number,
  minutes: number,
): IdleDecision {
  if (minutes <= 0) return { reset: false, gapSec: null, firstSeen: false };
  const prev = store.lastSeen.get(key);
  store.lastSeen.set(key, nowSec);
  if (store.lastSeen.size > PRUNE_AT) {
    for (const [k, v] of store.lastSeen) {
      if (nowSec - v > PRUNE_OLDER_THAN_SEC) store.lastSeen.delete(k);
    }
  }
  if (prev === undefined) return { reset: false, gapSec: null, firstSeen: true };
  const gap = nowSec - prev;
  return { reset: gap >= minutes * 60, gapSec: gap, firstSeen: false };
}
