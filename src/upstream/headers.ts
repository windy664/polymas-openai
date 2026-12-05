// headers.ts —— Upstream._headers()（含 sse 变体）+ urllib 上线时的两处改写
//
// ⚠️⚠️ 两个**上线时才会发生**的改写（对拍必须覆盖，否则线上 header 名就错了）：
//  ① urllib 只允许 ASCII header ⇒ Python 用
//     v.encode(latin-1, replace).decode(latin-1) 把非 ASCII 值（中文 cookie）落成 ?
//  ② urllib.request.Request.add_header 会 **capitalize()** 键名：
//     Content-Type → Content-type、accept → Accept、route → Route、User-Agent → User-agent
import { ORIGIN, ROUTE, USER_AGENT } from "./consts.ts";
import type { UpstreamConfig } from "./config.ts";

export type HeaderList = [string, string][];

/** Python Upstream._headers（**插入序 = 上线序**） */
export function buildHeaders(cfg: UpstreamConfig, sse = false): HeaderList {
  return [
    ["Cookie", cfg.cookie],
    ["Authorization", cfg.token],
    ["Zhsuid", cfg.zhsuid],
    ["Content-Type", "application/json;charset=UTF-8"],
    ["accept", sse ? "text/event-stream" : "application/json, text/plain, */*"],
    ["Accept-Language", "zh-CN"],
    ["Origin", ORIGIN],
    ["Referer", ROUTE],
    ["route", ROUTE],
    ["User-Agent", USER_AGENT],
  ];
}

/** Python _non_ascii(s)：any(ord(c) > 127) */
export function nonAscii(s: string): boolean {
  for (const ch of s) {
    if ((ch.codePointAt(0) as number) > 127) return true;
  }
  return false;
}

/** Python v.encode(latin-1, replace).decode(latin-1)：>0xFF 的码点落成 ? */
export function latin1Safe(v: string): string {
  let out = "";
  for (const ch of v) {
    out += (ch.codePointAt(0) as number) > 0xff ? "?" : ch;
  }
  return out;
}

/** Python str.capitalize()：首字符 upper + 其余 lower（**不是** title()） */
export function capitalizeHeaderName(k: string): string {
  if (!k) return k;
  const cps = Array.from(k);
  return (cps[0] as string).toUpperCase() + cps.slice(1).join("").toLowerCase();
}

/** _urllib_post/_urllib_post_stream 真正发出去的 header（值 latin-1 兜底 + 键 capitalize） */
export function wireHeaders(h: HeaderList): HeaderList {
  return h.map(([k, v]) => [capitalizeHeaderName(k), nonAscii(v) ? latin1Safe(v) : v]);
}
