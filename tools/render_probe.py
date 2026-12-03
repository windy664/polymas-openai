#!/usr/bin/env python3
"""用无头 chromium（CDP，**零第三方依赖**）核验生成的 HTML/SVG 产物。

⭐ 这是**通用**装置：跟「鹈鹕」没关系，任何「让模型生成一段可运行的前端产物」的题都能用。
   题目专属的判据在 `tools/rubric_*.py`；这里只负责**把事实测出来**。

为什么自己写 CDP 客户端：
  本机没有 playwright 的 python 包，但有 chromium ⇒ 直接说 CDP 协议最省事。
  WebSocket 客户端只用标准库（socket + struct）实现，握手 + 帧编解码 ~80 行。

⭐ 三个「探针踩过的坑」（写在这儿的理由）：
  1. **CSS `@keyframes` 动画不改 `transform` 属性，也不改行内 `style.transform`**
     ⇒ 只看属性 ⇒ 明明在动却判成「不动」。
     ⇒ 改用 **逐帧截图差分**（像素级）+ `document.getAnimations()` 双证据。
  2. **WebGL canvas 用 `toDataURL()` 读回是空白**（没开 `preserveDrawingBuffer`）
     ⇒ canvas 指纹法在 Three.js 场景上**恒定** ⇒ 判成「不动」。
     ⇒ 同样只能靠截图差分。
  3. **ES module 方式引入 Three.js 时 `window.THREE` 是 undefined**
     ⇒ 判「Three.js 没加载」是错的 ⇒ 判据要同时看 `window.THREE` 和源码形态。

能核验什么（都是**行为级**）：
  * 渲染有没有出来、有没有 JS 报错、有没有资源加载失败
  * **画面到底在不在动**（截图差分）
  * **车轮与踏板是否联动**（DOM 角度变化 / CSS 动画同期 / SMIL / 源码同源）
  * 几何：轮子同径同高、腿与踏板距离、鸟身位置（getBBox）
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
import zlib

CHROME_CANDIDATES = [
    "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
]


# ────────────────────────────── 极简 WebSocket 客户端 ──────────────────────────
class _WS:
    """只够用：文本帧、客户端掩码、服务端不掩码。"""

    def __init__(self, url: str):
        assert url.startswith("ws://"), url
        rest = url[5:]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout=30)
        self.sock.settimeout(30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("websocket 握手失败（连接被关）")
            buf += chunk
        head, self._buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError("websocket 握手失败: " + head.split(b"\r\n")[0].decode())

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("websocket 连接被关")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send(self, text: str) -> None:
        data = text.encode()
        mask = os.urandom(4)
        head = bytearray([0x81])
        n = len(data)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        head += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(head) + masked)

    def recv(self) -> str:
        chunks: list[bytes] = []
        while True:
            b0, b1 = self._read(2)
            fin = b0 & 0x80
            opcode = b0 & 0xF
            masked = b1 & 0x80
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if masked else b""
            data = self._read(length)
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise RuntimeError("websocket 被对端关闭")
            if opcode == 0x9:
                continue
            chunks.append(data)
            if fin:
                break
        return b"".join(chunks).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


# ────────────────────────────── CDP ──────────────────────────────
class CDP:
    def __init__(self, ws_url: str):
        self.ws = _WS(ws_url)
        self._id = 0
        self.events: list[dict] = []

    def call(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = json.loads(self.ws.recv())
            except socket.timeout:
                continue
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)
        raise TimeoutError(f"{method} 超时")

    def drain(self, seconds: float) -> None:
        end = time.time() + seconds
        old = self.ws.sock.gettimeout()
        self.ws.sock.settimeout(0.4)
        try:
            while time.time() < end:
                try:
                    msg = json.loads(self.ws.recv())
                except socket.timeout:
                    continue
                except Exception:
                    break
                self.events.append(msg)
        finally:
            try:
                self.ws.sock.settimeout(old)
            except Exception:
                pass

    def close(self) -> None:
        self.ws.close()


# ────────────────────────────── PNG 解码 ──────────────────────────────
def _png_rows(data: bytes):
    """⇒ (w, h, 行生成器)。行是 bytearray，长度 w*bpp。"""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"
    pos = 8
    w = h = 0
    bpp = 3
    idat = bytearray()
    while pos < len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, depth, color = struct.unpack(">IIBB", body[:10])
            assert depth == 8 and color in (2, 6), f"不支持的 PNG depth={depth} color={color}"
            bpp = 4 if color == 6 else 3
        elif typ == b"IDAT":
            idat += body
        elif typ == b"IEND":
            break
        pos += 12 + ln
    raw = zlib.decompress(bytes(idat))
    stride = w * bpp
    prev = bytearray(stride)
    p = 0
    for _y in range(h):
        ft = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if ft == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ft == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pp = a + b - c
                pa, pb, pc = abs(pp - a), abs(pp - b), abs(pp - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        yield w, bpp, line
        prev = line


def png_stats(data: bytes) -> dict:
    """颜色分布 + 主体像素占比（相对最常见色）。"""
    counts: dict[tuple[int, int, int], int] = {}
    total = 0
    w = h = 0
    for w, bpp, line in _png_rows(data):
        for x in range(w):
            o = x * bpp
            c = (line[o], line[o + 1], line[o + 2])
            counts[c] = counts.get(c, 0) + 1
            total += 1
    if not total:
        return {"w": 0, "h": 0, "distinct_colors": 0, "bg_ratio": 1.0, "content_ratio": 0.0}
    top = max(counts.values())
    return {"w": w, "h": h, "distinct_colors": len(counts),
            "bg_ratio": round(top / total, 4),
            "content_ratio": round(1 - top / total, 4)}


def png_diff(a: bytes, b: bytes, step: int = 3) -> float:
    """两张图的像素差异占比（按 step 抽样，避免太慢）。"""
    ra, rb = _png_rows(a), _png_rows(b)
    diff = 0
    same = 0
    n = 0
    for (wa, bpa, la), (wb, bpb, lb) in zip(ra, rb):
        if wa != wb:
            return 1.0
        for x in range(0, wa, step):
            o = x * bpa
            p = x * bpb
            n += 1
            if abs(la[o] - lb[p]) > 12 or abs(la[o + 1] - lb[p + 1]) > 12 \
                    or abs(la[o + 2] - lb[p + 2]) > 12:
                diff += 1
            else:
                same += 1
    return round(diff / max(1, n), 5)


# ────────────────────────────── 页面探针 JS ──────────────────────────────
PROBE_JS = r"""
(() => {
  const hash = (s) => { let h1 = 5381, h2 = 52711;
    for (let i = 0; i < s.length; i++) { const c = s.charCodeAt(i);
      h1 = ((h1 << 5) + h1 + c) >>> 0; h2 = ((h2 << 5) + h2 + c) >>> 0; }
    return h1.toString(16) + '-' + h2.toString(16); };
  const els = Array.from(document.querySelectorAll('*'));
  const nm = (e) => ((e.id || '') + ' ' + (e.getAttribute && (e.getAttribute('class') || '')) || '').toLowerCase();
  const bb = (e) => { try { const b = e.getBBox();
      return [Math.round(b.x), Math.round(b.y), Math.round(b.width), Math.round(b.height)]; }
    catch (_) { return null; } };
  const ct = (e) => { try { return getComputedStyle(e).transform || ''; } catch (_) { return ''; } };
  const o = {};
  o.t = Date.now();
  o.elems = els.length;
  o.svgCount = document.querySelectorAll('svg').length;
  o.canvasCount = document.querySelectorAll('canvas').length;
  o.bodyLen = (document.body ? document.body.innerHTML.length : 0);
  o.circles = Array.from(document.querySelectorAll('circle')).slice(0, 80).map(c => ({
    cx: parseFloat(c.getAttribute('cx') || '0'), cy: parseFloat(c.getAttribute('cy') || '0'),
    r: parseFloat(c.getAttribute('r') || '0'), id: c.id || '',
    cls: (c.getAttribute('class') || '').slice(0, 48), fill: c.getAttribute('fill') || '',
    stroke: c.getAttribute('stroke') || '', bb: bb(c), ct: ct(c) }));
  o.paths = document.querySelectorAll('path').length;
  o.polys = document.querySelectorAll('polygon').length;
  o.lines = document.querySelectorAll('line').length;
  o.el = document.querySelectorAll('ellipse').length;
  o.trAttr = els.filter(e => e.getAttribute && e.getAttribute('transform')).slice(0, 150).map(e => ({
    tag: e.tagName, id: e.id || '', cls: (e.getAttribute('class') || '').slice(0, 48),
    tr: e.getAttribute('transform'), ct: ct(e) }));
  o.trStyle = els.filter(e => e.style && e.style.transform).slice(0, 150).map(e => ({
    tag: e.tagName, id: e.id || '', cls: (e.getAttribute('class') || '').slice(0, 48),
    tr: e.style.transform, ct: ct(e) }));
  o.smil = Array.from(document.querySelectorAll('animateTransform,animate,animateMotion')).slice(0, 80).map(e => ({
    tag: e.tagName, attr: e.getAttribute('attributeName') || '', type: e.getAttribute('type') || '',
    from: e.getAttribute('from') || '', to: e.getAttribute('to') || '', vals: e.getAttribute('values') || '',
    dur: e.getAttribute('dur') || '', begin: e.getAttribute('begin') || '',
    repeat: e.getAttribute('repeatCount') || '',
    target: e.getAttribute('href') || e.getAttribute('xlink:href') || '' }));
  // ⭐ CSS / Web Animations：拿动画名、目标、时长、播放状态
  try {
    o.anims = (document.getAnimations ? document.getAnimations() : []).slice(0, 60).map(a => {
      const t = a.effect && a.effect.target;
      const tm = a.effect && a.effect.getTiming ? a.effect.getTiming() : {};
      return { name: a.animationName || (a.constructor && a.constructor.name) || '',
        id: t ? (t.id || '') : '', cls: t && t.getAttribute ? (t.getAttribute('class') || '').slice(0, 48) : '',
        dur: tm.duration, delay: tm.delay, play: a.playState,
        cur: a.currentTime === null ? null : Math.round(Number(a.currentTime)) };
    });
  } catch (e) { o.anims = []; }
  o.canvases = Array.from(document.querySelectorAll('canvas')).slice(0, 4).map(c => {
    try { return { w: c.width, h: c.height, fp: hash(c.toDataURL()) }; }
    catch (e) { return { err: String(e) }; } });
  o.bgLayers = els.filter(e => /bg|background|sky|cloud|road|ground|grass|tree|scroll|roadside|street|hills/i.test(nm(e)))
    .slice(0, 40).map(e => ({ tag: e.tagName, id: e.id || '',
      cls: (e.getAttribute('class') || '').slice(0, 48),
      tr: e.getAttribute && e.getAttribute('transform'), sty: e.style && e.style.transform,
      ct: ct(e) }));
  o.parts = {};
  for (const [k, re] of Object.entries({
      wheel: /wheel|tire|tyre|轮/,
      pedal: /pedal|crank|踏板|曲柄/,
      leg: /leg|foot|腿|脚/,
      wing: /wing|翅/,
      beak: /beak|bill|喙|嘴/,
      body: /body|bird|pelican|鸟|身/,
      frame: /frame|bike|bicycle|车架|frame-/})) {
    o.parts[k] = els.filter(e => re.test(nm(e))).slice(0, 12).map(e => ({
      tag: e.tagName, id: e.id || '', cls: (e.getAttribute('class') || '').slice(0, 48),
      tr: e.getAttribute && e.getAttribute('transform'), sty: e.style && e.style.transform,
      ct: ct(e), bb: bb(e) }));
  }
  o.hasTHREE = (typeof window.THREE !== 'undefined');
  o.title = document.title;
  return JSON.stringify(o);
})()
"""


def _angle_of(s: str | None) -> float | None:
    """从 transform 串里抽旋转角（度）：rotate(a) / matrix(...) 都能抽。"""
    if not s:
        return None
    s = s.strip()
    m = re.search(r"rotate\(\s*(-?\d+(?:\.\d+)?)", s)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    m = re.search(r"matrix\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", s)
    if m:
        try:
            import math
            return round(math.degrees(math.atan2(float(m.group(2)), float(m.group(1)))), 3)
        except ValueError:
            return None
    return None


def _pick_angle(parts: list[dict]) -> float | None:
    vals = []
    for e in parts:
        a = _angle_of(e.get("tr")) or _angle_of(e.get("ct"))
        if a is None:
            a = _angle_of(e.get("sty"))
        if a is not None:
            vals.append(a)
    return vals[0] if vals else None


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    found = shutil.which("chromium") or shutil.which("google-chrome")
    if not found:
        raise RuntimeError("找不到 chromium")
    return found


def render_probe(path: str, *, samples: int = 3, gap: float = 1.0,
                shot_dir: str | None = None, viewport: str = "1000,700") -> dict:
    """加载本地文件，采样 N 次（每次都截图）⇒ 行为级证据包。"""
    chrome = find_chrome()
    url = "file://" + os.path.abspath(path)
    port = 9300 + (os.getpid() % 300)
    profile = tempfile.mkdtemp(prefix="pelican-cdp-")
    proc = subprocess.Popen(
        [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
         "--hide-scrollbars", "--allow-file-access-from-files",
         "--autoplay-policy=no-user-gesture-required",
         f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
         f"--window-size={viewport}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    result: dict = {"file": path, "url": url}
    try:
        ws_url = None
        deadline = time.time() + 25
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
                    tabs = json.loads(r.read().decode())
                pages = [t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                pass
            time.sleep(0.3)
        if not ws_url:
            result["error"] = "chromium 没起来（拿不到 CDP target）"
            return result

        cdp = CDP(ws_url)
        try:
            cdp.call("Page.enable")
            cdp.call("Runtime.enable")
            cdp.call("Log.enable")
            cdp.call("Network.enable")
            cdp.call("Page.navigate", {"url": url})
            loaded = False
            end = time.time() + 25
            while time.time() < end:
                cdp.drain(0.3)
                if any(ev.get("method") == "Page.loadEventFired" for ev in cdp.events):
                    loaded = True
                    break
            result["load_event"] = loaded
            cdp.drain(0.8)

            snaps: list[dict] = []
            pngs: list[bytes] = []
            for i in range(samples):
                r = cdp.call("Runtime.evaluate",
                             {"expression": PROBE_JS, "returnByValue": True, "awaitPromise": False})
                val = (r.get("result") or {}).get("value")
                snaps.append(json.loads(val) if isinstance(val, str) else {})
                shot = cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=30)
                pngs.append(base64.b64decode(shot.get("data", "")))
                if i < samples - 1:
                    cdp.drain(gap)

            if shot_dir:
                os.makedirs(shot_dir, exist_ok=True)
                out = os.path.join(shot_dir, os.path.basename(path) + ".png")
                with open(out, "wb") as f:
                    f.write(pngs[-1])
                result["screenshot"] = out
            result["png_bytes"] = len(pngs[-1]) if pngs else 0
            try:
                result["image"] = png_stats(pngs[-1]) if pngs else {}
            except Exception as e:
                result["image_error"] = str(e)
            diffs = []
            for a, b in zip(pngs, pngs[1:]):
                try:
                    diffs.append(png_diff(a, b))
                except Exception:
                    diffs.append(0.0)
            result["frame_diffs"] = diffs

            js_errors, net_errors = [], []
            for ev in cdp.events:
                m = ev.get("method")
                if m == "Runtime.exceptionThrown":
                    d = (ev.get("params") or {}).get("exceptionDetails") or {}
                    txt = (d.get("exception") or {}).get("description") or d.get("text") or ""
                    js_errors.append(str(txt)[:400])
                elif m == "Runtime.consoleAPICalled":
                    p = ev.get("params") or {}
                    if p.get("type") in ("error", "assert"):
                        args = " ".join(str(a.get("value", a.get("description", "")))
                                        for a in (p.get("args") or []))
                        js_errors.append(f"console.{p.get('type')}: {args}"[:400])
                elif m == "Log.entryAdded":
                    e = (ev.get("params") or {}).get("entry") or {}
                    if e.get("level") == "error":
                        net_errors.append(f"{e.get('source')}: {e.get('text')}"[:300])
                elif m == "Network.loadingFailed":
                    p = ev.get("params") or {}
                    net_errors.append(f"loadingFailed: {p.get('errorText')} {p.get('type')}"[:300])
            result["js_errors"] = js_errors
            result["net_errors"] = net_errors
            result["snapshots"] = snaps
        finally:
            cdp.close()
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(profile, ignore_errors=True)
    return result


def _wheel_pair(circles: list[dict]) -> tuple[dict | None, dict | None]:
    """挑出「两只轮子」：优先同径同高的一对，取半径最大的。
    ⚠️ 不能取前两个 circle —— 轮毂小圆会把判据带沟里。"""
    real = [c for c in circles if float(c.get("r") or 0) > 0]
    if len(real) < 2:
        return (real[0] if real else None), None
    best = None
    for i in range(len(real)):
        for j in range(i + 1, len(real)):
            a, b = real[i], real[j]
            ra, rb = float(a["r"]), float(b["r"])
            ca, cb = float(a["cy"]), float(b["cy"])
            if abs(ra - rb) <= 0.10 * max(ra, rb) and abs(ca - cb) <= 8:
                score = min(ra, rb)
                if best is None or score > best[0]:
                    best = (score, a, b)
    if best:
        return best[1], best[2]
    real.sort(key=lambda c: -float(c["r"]))
    return real[0], real[1]


def analyse(probe: dict) -> dict:
    """把探针结果整理成「在动吗 / 联动吗 / 有错吗 / 几何对不对」。"""
    snaps = probe.get("snapshots") or []
    out: dict = {"ok": bool(snaps), "samples": len(snaps)}
    if not snaps:
        return out
    s0 = snaps[0]
    s1 = snaps[1] if len(snaps) > 1 else snaps[0]
    parts = s0.get("parts") or {}

    diffs = probe.get("frame_diffs") or []
    out["frame_diffs"] = diffs
    out["max_frame_diff"] = max(diffs) if diffs else 0.0
    moving_pixels = any(d > 0.002 for d in diffs)

    canvas_changed = False
    for i in range(len(snaps) - 1):
        a = snaps[i].get("canvases") or []
        b = snaps[i + 1].get("canvases") or []
        if a and b and len(a) == len(b):
            if any((x.get("fp") != y.get("fp")) for x, y in zip(a, b)):
                canvas_changed = True
    tr_changed = False
    for i in range(len(snaps) - 1):
        for key in ("trAttr", "trStyle"):
            a = snaps[i].get(key) or []
            b = snaps[i + 1].get(key) or []
            if len(a) == len(b) and a:
                if any((x.get("tr") != y.get("tr")) or (x.get("ct") != y.get("ct"))
                       for x, y in zip(a, b)):
                    tr_changed = True
    bg_changed = False
    for i in range(len(snaps) - 1):
        a = snaps[i].get("bgLayers") or []
        b = snaps[i + 1].get("bgLayers") or []
        if len(a) == len(b) and a:
            if any((x.get("tr") or x.get("sty") or x.get("ct"))
                   != (y.get("tr") or y.get("sty") or y.get("ct")) for x, y in zip(a, b)):
                bg_changed = True

    anims = s0.get("anims") or []
    running = [a for a in anims if a.get("play") == "running"]
    out["css_anims"] = len(anims)
    out["css_anims_running"] = len(running)
    out["css_anim_names"] = sorted({a.get("name", "") for a in running})[:12]
    # 背景滚动动画（CSS 名字或目标层命中）
    bg_anims = [a for a in running if re.search(
        r"scroll|bg|background|move|translate|marq|pan|road|hill|cloud",
        f"{a.get('name','')} {a.get('id','')} {a.get('cls','')}", re.I)]
    out["bg_anim_running"] = len(bg_anims)

    out["canvas_changed"] = canvas_changed
    out["transform_changed"] = tr_changed
    out["bg_moved"] = bool(bg_changed or bg_anims)
    out["smil_anim"] = len(s0.get("smil") or [])
    out["moving"] = bool(moving_pixels or canvas_changed or tr_changed or running)
    out["motion_evidence"] = []
    if moving_pixels:
        out["motion_evidence"].append(f"截图差分 {out['max_frame_diff']}")
    if canvas_changed:
        out["motion_evidence"].append("canvas 指纹变化")
    if tr_changed:
        out["motion_evidence"].append("DOM transform 变化")
    if running:
        out["motion_evidence"].append(f"{len(running)} 条 CSS 动画在跑")
    out["elems"] = s0.get("elems")
    out["svg_count"] = s0.get("svgCount")
    out["canvas_count"] = s0.get("canvasCount")
    out["has_three_global"] = bool(s0.get("hasTHREE"))
    out["parts"] = {k: len(v) for k, v in parts.items()}
    out["js_errors"] = probe.get("js_errors") or []
    out["net_errors"] = probe.get("net_errors") or []
    out["image"] = probe.get("image")

    # ── 联动判定：**分别**看「轮↔踏板」和「轮↔腿」两条链 ───────
    #    ⚠️ 必须拆开：只判「轮↔踏板」会把「腿不动」的产物放过（实测踩过）
    def _angles(key: str, i: int) -> float | None:
        return _pick_angle((snaps[i].get("parts") or {}).get(key) or [])

    def _chain(a_key: str, b_key: str) -> dict:
        chain: dict = {"linked": False, "evidence": []}
        a0, a1 = _angles(a_key, 0), _angles(a_key, 1)
        b0, b1 = _angles(b_key, 0), _angles(b_key, 1)
        if a0 is not None and a1 is not None:
            chain["a_change"] = round(a1 - a0, 3)
        if b0 is not None and b1 is not None:
            chain["b_change"] = round(b1 - b0, 3)
        if chain.get("a_change") and chain.get("b_change") is not None:
            if abs(chain["a_change"]) > 0.5 and abs(chain["b_change"]) > 0.5:
                chain["ratio"] = round(chain["b_change"] / chain["a_change"], 4)
                chain["dom_evidence"] = (
                    f"DOM 角度同步变化（Δ{a_key}={chain['a_change']} "
                    f"Δ{b_key}={chain['b_change']} 比={chain['ratio']}）")
        return chain

    def _anim_targets(keywords: str) -> list[dict]:
        return [a for a in running if re.search(
            keywords, (a.get("id", "") + " " + a.get("cls", "")), re.I)]

    w_anims = _anim_targets(r"wheel|tire|tyre|轮|spin")
    p_anims = _anim_targets(r"pedal|crank|踏板|曲柄")
    l_anims = _anim_targets(r"leg|foot|腿|脚|thigh|shin")

    def _css_chain(others: list[dict]) -> list[str]:
        if not (w_anims and others):
            return []
        wd = {a.get("dur") for a in w_anims}
        od = {a.get("dur") for a in others}
        common = wd & od
        if common:
            return [f"CSS 动画时长相同（{sorted(common)[0]}ms）⇒ 同周期"]
        return []

    def _assemble(chain: dict, others: list[dict]) -> dict:
        """⭐ 有 CSS 动画时**只用强证据**（周期是否相同）：
        「都在动」≠「同周期」—— 不同周期的轮和腿也算不同步。
        只有这一侧没有 CSS 动画（JS 驱动）时，才退回弱的 DOM 证据。"""
        css_ev = _css_chain(others)
        if others:
            chain["evidence"] = css_ev
            chain["dom_both_changed"] = bool(chain.get("dom_evidence"))
        else:
            chain["evidence"] = [chain["dom_evidence"]] if chain.get("dom_evidence") else []
        chain["linked"] = bool(chain["evidence"])
        return chain

    wheel_pedal = _assemble(_chain("wheel", "pedal"), p_anims)
    wheel_leg = _assemble(_chain("wheel", "leg"), l_anims)

    smil_by_target: dict[str, list[dict]] = {}
    for e in (s0.get("smil") or []):
        if e.get("tag") == "animateTransform":
            smil_by_target.setdefault((e.get("target") or "").strip("#"), []).append(e)
    wheel_smil = [k for k in smil_by_target if re.search(r"wheel|tire|tyre|轮", k, re.I)]
    pedal_smil = [k for k in smil_by_target if re.search(r"pedal|crank|踏板|曲柄", k, re.I)]
    leg_smil = [k for k in smil_by_target if re.search(r"leg|foot|腿", k, re.I)]
    if wheel_smil and pedal_smil:
        wheel_pedal["evidence"].append("SMIL animateTransform 同时驱动轮与踏板")
    if wheel_smil and leg_smil:
        wheel_leg["evidence"].append("SMIL animateTransform 同时驱动轮与腿")

    for ch in (wheel_pedal, wheel_leg):
        ch["linked"] = bool(ch["evidence"])
        ch["via"] = ch["evidence"][0] if ch["evidence"] else None

    out["linkage"] = {
        "wheel_pedal": wheel_pedal,
        "wheel_leg": wheel_leg,
        "has_leg": bool(l_anims) or bool(parts.get("leg")),
        "linked": bool(wheel_pedal["linked"] or wheel_leg["linked"]),
        "evidence": wheel_pedal["evidence"] + wheel_leg["evidence"],
    }
    out["linkage"]["via"] = (wheel_pedal["evidence"] + wheel_leg["evidence"] or [None])[0]
    return out
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--shots", help="截图输出目录")
    args = ap.parse_args()
    probe = render_probe(args.file, shot_dir=args.shots)
    res = analyse(probe)
    if args.json:
        print(json.dumps({"probe": {k: v for k, v in probe.items() if k != "snapshots"},
                          "analysis": res}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
