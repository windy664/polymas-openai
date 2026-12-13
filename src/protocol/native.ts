// native.ts —— 各家模型的**原生工具调用信封**兜底识别（2026-12-07）
//
// ⭐ 为什么需要（真实事故取证）：
//    DeepSeek 原生 DSML 信封（官方字节：<｜DSML｜ calls> / <｜DSML｜ invoke name=…> /
//    <｜DSML｜ parameter name=… string="true">…</｜DSML｜ parameter>），
//    网关只认 <tool name="…"> ⇒ 判成纯文本（tool_calls=0、proto_broken=0，静默）
//    ⇒ 原样回给客户端 ⇒ 客户端存进历史 ⇒ 下一轮作为 [助手] 再喂回上游
//    （trace 23:34:04 / 23:35:30 两条 question 里都有它）⇒ 自我强化。
//
// ⭐ 只做**解析侧兜底**：<tool> 标签协议一个字节不改（2026-12-07 五家真实探针：
//    deepseek / kimi / glm / qwen / doubao 全部 finish=tool_calls、tool_calls=1）。
//    只有在**没解析出任何 <tool> 调用**时才认原生信封。
//
// ⛔⛔ 2026-12-07 用户纠正：**不许拿别的版本的模型当依据**。
//    本文件第一版给 Kimi 写的是 K2 的 <|tool_calls_section_begin|> 那套 —— 那是开源 K2 权重的格式，
//    而生产只有 kimi-k3.1-pro（HF: moonshotai/Kimi-K3.1-Pro，tokenizer 里**根本没有**工具专用 token）。
//    同理 GLM-4.5 / Qwen3 的模板也不能拿来套生产的 glm-5.2/5.3、qwen3.7/3.8 ⇒ 那两个分支已删。
//    现在只留两条**有依据**的：
//      ① DeepSeek DSML —— 生产真吐过（trace 实证，形状按实测字节）
//      ② Kimi K3 XTML  —— 官方 encoding_k3.py 的渲染规则（见下方注释）
//    要加别的家族，先去官方源把形状查实，别问模型（它只会照着你给的说法编）。
import { PyDict, pyDumps, pyLoads, pyStrip, type PyVal } from "./pyjson.ts";
import { coerce, type Call, type ToolSpecs } from "./tags.ts";
import { collapseStrayClosers } from "./degeneration.ts";

/** 一个认出来的原生调用块 */
interface RawBlock {
  family: string;
  name: string;
  span: [number, number];
  /** JSON 形态的参数表（Kimi XTML 的 <|open|>json 块） */
  args: PyDict | null;
  /** 文本形态的键值：[键, 原文, 是否字符串]（DSML parameter / XTML argument） */
  kv: [string, string, string][] | null;
  /** 认出来了但不能用（截断 / 参数坏） */
  reason: string;
}

interface Scan {
  blocks: RawBlock[];
  spans: [number, number][];
  truncated: boolean;
  families: string[];
  /** ⭐ 上游把闭合标签写成无名 `</｜DSML｜>` 的次数（2026-12-07 生产实证） */
  abbrev: number;
  /** ⭐ 上游**不写 `</invoke>`**、只靠外层 `</calls>` 收口的次数（2026-12-08 生产实证） */
  outerClosed: number;
  /** ⭐ 分隔符只写一侧竖线的标签数（`</DSML｜ calls>` / `<｜DSML>`，2026-12-08 生产实证） */
  oneSided: number;
}

function newScan(): Scan {
  return { blocks: [], spans: [], truncated: false, families: [], abbrev: 0, outerClosed: 0, oneSided: 0 };
}

function noteFamily(out: Scan, f: string): void {
  if (!out.families.includes(f)) out.families.push(f);
}

const ATTR_RE = /([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/g;

// ⭐⭐ 2026-12-07 协议转换冒烟（真上游 deepseek-v4.1-flash）抓到的实证：
//    上游把 DSML 参数的引号写成**弯引号** —— name=“message” string=“true”。
//    旧正则只认 ASCII 的 " 和 ' ⇒ 无引号分支把 “message” 整串当键名
//    ⇒ 派出的调用参数键是 “message” ⇒ 不合 schema（客户端/冒烟都判参数错）。
//    ⇒ 取值时把首尾的弯引号一并剥掉（直引号本来就被正则那两个分支吃掉了）。
const CURLY_Q_RE = /^[\u201c\u201d\u2018\u2019]+|[\u201c\u201d\u2018\u2019]+$/g;
function unquote(v: string): string {
  if (!v) return v;
  if (!/[\u201c\u201d\u2018\u2019]/.test(v)) return v;
  return v.replace(CURLY_Q_RE, "");
}

function attrOf(s: string, key: string): string {
  ATTR_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = ATTR_RE.exec(s)) !== null) {
    if (m[1] === key) {
      return unquote(m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] || "")));
    }
  }
  return "";
}

/** 去掉紧邻开/闭标签的那一个换行（保留其余缩进与内容） */
function trimTagValue(raw: string): string {
  let s = raw;
  if (s.startsWith("\r\n")) s = s.slice(2);
  else if (s.startsWith("\n")) s = s.slice(1);
  if (s.endsWith("\r\n")) s = s.slice(0, -2);
  else if (s.endsWith("\n")) s = s.slice(0, -1);
  return s;
}

function noteList(d: Record<string, any>, key: string, v: string): void {
  const cur = d[key];
  if (Array.isArray(cur)) { if (!cur.includes(v)) cur.push(v); }
  else d[key] = [v];
}

// ── ① DeepSeek DSML ─────────────────────────────────────────────────────
//
// ⭐⭐ 官方依据（2026-12-07 用户纠正「怎么一直都是搞错的」后重新查实）：
//   deepseek-ai/DeepSeek-V4.1-Flash 的 chat_template.jinja + encoding/encoding.py：
//     dsml_token              = "｜DSML｜"      ← **单竖线**
//     tool_calls_block_name  = " calls"        ← **带前导空格**（V4 是 <｜DSML｜tool_calls> 无空格）
//     tool_call_tag_name     = " invoke"
//     tool_parameter_tag_name= " parameter"
//     参数模板：'<｜DSML｜ parameter name="{key}" string="{is_str}">{value}</｜DSML｜ parameter>'
//     string="true" ⇒ 值是**原样文本**；string="false" ⇒ 值必须是 **JSON 字面量**
//   ⚠️ 以前这里写的是「实测字节 <｜｜DSML｜｜ …>」⇒ **双竖线是我们自己教错的**
//      （生产吐双竖线是因为我们教了双竖线 ⇒ 拿它当依据 = 自证型假绿）。
//   ⇒ **教学**侧按官方单竖线；**解析**侧必须容忍上游实吐的变体（见下面分隔符注释）。
//   ⇒ V4 的无空格写法 <｜DSML｜tool_calls> / <｜DSML｜invoke …> 也一并容忍。
// ⭐ 官方 DSML 分隔符是**单竖线** `｜DSML｜`（dsml_token = "｜DSML｜"）—— 教学侧照此教。
// ⚠️⚠️ 2026-12-07 生产实证（16:46:55 / 16:49:25，trace 原文）：上游 deepseek **自己**
//    就会吐 <｜｜DSML｜｜ …>（双全角）与 <｜｜DSML｜| …>（混合）⇒ 只认单竖线 ⇒
//    这些调用**一个都派不出来**，而且 proto_broken=0（**静默丢**，用户看不到任何报错）。
//    ⇒ 解析侧分隔符放宽到 **1~2 个竖线**（全角 ｜ / 半角 | 各独立，左右不必对称）。
//    标签名允许前导空格（官方 V4.1 的 " calls" / " invoke" / " parameter"）。
// ⚠️ 分隔符**容忍全角/半角混合**：官方是全角 `｜DSML｜`；上游偶尔写半角 `|DSML|`；
//    修复层把「紧跟 < 或紧接 >」的全角还原成半角 ⇒ 实测会出现 <|DSML｜ calls> 这种混合体。
//    ⇒ 左右两侧各独立接受 [｜|]，不要求对称。
// ⚠️⚠️ 2026-12-07 第二种生产实证（trace 20:40:55 / 20:53:59）：上游还会把
//    `</｜DSML｜ parameter>` **缩写**成 `</｜DSML｜>` —— 标签名整个省掉。
//    旧正则要求标签名必填 ⇒ 这个结束标记不被识别 ⇒ parameter 永不闭合 ⇒
//    参数值丢失，但 invoke 正常闭合 ⇒ 网关判「块完整」（truncated=0 / proto_broken=0）
//    ⇒ 照派 arguments:{} ⇒ 客户端报 `read: path Missing key. Arguments provided: {}`。
//    ⇒ 标签名改为**可选**，无名标签按「最近未闭合的标签」收口（见 scanDsml）。
// ⚠️⚠️ 2026-12-08 第三种生产实证（217 条 DSML 答复里 5 条）：上游会**漏写一侧竖线** ——
//    `</DSML｜ calls>`（缺左）、`<｜DSML>`（缺右）。旧正则要求两侧都有竖线 ⇒ 这些收尾
//    认不出 ⇒ 参数齐全也被判 native_truncated ⇒ 502。⇒ 两侧各放宽到 0~2 个竖线，
//    ⛔ 但「是不是 DSML 标签」交给循环里的守卫：**至少一侧必须有竖线**
//       （两侧都没有 ⇒ 那是正文里提到 DSML 这个词，不许当标签）。
const DSML_TAG_RE = /<(\/?)[｜|]{0,2}\s*DSML\s*[｜|]{0,2}\s*([A-Za-z_][A-Za-z0-9_]*)?([^>]*)>/g;
// ⚠️⚠️ 2026-12-08 生产实证（trace 08:58:12 answer）：上游**完全丢掉** ｜DSML｜ 前缀，
//    直接吐裸标签，而且和 <tool> 外壳混用：
//      <tool name="shell"><parameter name="command">…</parameter></tool>
//      <invoke name="websearch"><parameter name="query">…</parameter></invoke>
//    旧逻辑只在前缀形态下扫 ⇒ 第二个 <invoke> 认不出 ⇒ **静默丢调用**（broken=false，
//    残片 </parameter></invoke> 还漏进正文）。⇒ 增加「裸标签」通道：
//    只在**没有 DSML 前缀**、且文本里确实有裸 <invoke>/<calls> 时启用；
//    且裸模式下**不许**用「无 invoke 就建隐式块」的兜底（那种情况交给 bareargs）。
const BARE_DSML_TAG_RE = /<(\/?)\s*(calls|invoke|parameter|function_call|function_calls)\b([^>]*)>/gi;

function scanDsml(src: string, out: Scan, re: RegExp = DSML_TAG_RE, allowImplicit: boolean = true): void {
  re.lastIndex = 0;
  let m: RegExpExecArray | null;
  let outerStart = -1;
  let outerEnd = -1;
  let inv: { name: string; start: number; kv: [string, string, string][] } | null = null;
  let pOpen: { k: string; strFlag: string; start: number } | null = null;
  let seen = false;
  while ((m = re.exec(src)) !== null) {
    // ⚠️ 正则两侧都允许 0 个竖线（为容忍漏写一侧）⇒ 这里必须守住「至少一侧有竖线」，
    //    否则正文里一句「<DSML calls> 这种写法」就会被当成工具块。
    //    ⛔ 只对**带 ｜DSML｜ 前缀**的通道生效：裸标签通道（BARE_DSML_TAG_RE）本来就没有竖线。
    //    2026-12-08 本地判据抓到的真回归：守卫套到裸通道上 ⇒ 裸 <invoke> 整块被跳过。
    const stickToBars = re === DSML_TAG_RE;
    if (stickToBars) {
      const body = m[0].slice(1).replace(/^\//, "");
      const hasLeftBar = /^[｜|]/.test(body);
      const hasRightBar = /DSML\s*[｜|]/.test(body);
      if (!hasLeftBar && !hasRightBar) continue;
      if (!hasLeftBar || !hasRightBar) out.oneSided++;
    }
    seen = true;
    const closing = m[1] === "/";
    const tag = (m[2] || "").toLowerCase();
    const attrs = m[3] || "";
    const tagEnd = m.index + m[0].length;
    if (tag === "") {
      // ⭐ 无名标签（`</｜DSML｜>`）：按最近的未闭合块收口 —— 先 parameter，再 invoke。
      //   上游实证形态：`<｜DSML｜ parameter name="path" string="true">/…/x.yml</｜DSML｜>`
      //   ⇒ 这里必须把值收进 kv，否则参数丢失且所有诊断位都是 0（静默）。
      if (closing) {
        if (pOpen && inv) {
          inv.kv.push([pOpen.k, trimTagValue(src.slice(pOpen.start, m.index)), pOpen.strFlag]);
          pOpen = null;
          out.abbrev++;
        } else if (inv) {
          out.blocks.push({ family: "dsml", name: inv.name || "?", span: [inv.start, tagEnd], args: null, kv: inv.kv, reason: inv.name ? "" : "native_no_name" });
          inv = null;
          out.abbrev++;
        }
      }
      continue;
    }
    if (tag === "calls" || tag === "function_calls") {
      if (!closing) { if (outerStart < 0) outerStart = m.index; }
      else outerEnd = tagEnd;
      continue;
    }
    if (tag === "invoke" || tag === "function_call") {
      if (!closing) {
        if (inv) {
          out.truncated = true;
          out.blocks.push({ family: "dsml", name: inv.name || "?", span: [inv.start, src.length], args: null, kv: null, reason: "native_truncated" });
          inv = null;
        }
        inv = { name: attrOf(attrs, "name"), start: m.index, kv: [] };
        pOpen = null;
      } else if (inv) {
        out.blocks.push({ family: "dsml", name: inv.name || "?", span: [inv.start, tagEnd], args: null, kv: inv.kv, reason: inv.name ? "" : "native_no_name" });
        inv = null;
        pOpen = null;
      }
      continue;
    }
    if (tag === "parameter") {
      if (!closing) {
        // ⭐⭐ 2026-12-07 生产实证（trace 20:49:58）：上游把 `<｜DSML｜ invoke name="shell">`
        //   **整行**丢了，parameter 直接挂在 calls 下 ⇒ 工具名彻底缺失 ⇒ 整块被判散文
        //   回给客户端（用户看到一堆 XML）。这里先建**隐式块**把参数收进来，
        //   工具名留空，由 extractNativeCalls 按 schema 唯一匹配反推（不唯一就不猜）。
        if (!inv && allowImplicit) inv = { name: "", start: m.index, kv: [] };
        if (!inv) continue;
        pOpen = { k: attrOf(attrs, "name"), strFlag: attrOf(attrs, "string"), start: tagEnd };
      } else if (pOpen && inv) {
        inv.kv.push([pOpen.k, trimTagValue(src.slice(pOpen.start, m.index)), pOpen.strFlag]);
        pOpen = null;
      }
      continue;
    }
  }
  if (!seen) return;
  noteFamily(out, "dsml");
  if (inv) {
    // ⭐⭐ 2026-12-08 生产实证（用户第 16 次报 50113 后从 trace 挖出来）：
    //   上游**根本不写 `</｜DSML｜ invoke>`**，只用外层 `</｜DSML｜ calls>` 收口。
    //   trace 实测 215 条 DSML 答复里只有 25 条写了 `</invoke>`、57 条写了 `</calls>`。
    //   旧逻辑只认 `</invoke>` ⇒ 参数**全都收齐了**也照样判 native_truncated
    //   ⇒ 502「truncated; not executed」⇒ 客户端 50113，整轮对话废掉。
    //   ⚠️ 判据必须是**可证的**：外层信封已闭合 + 每个 parameter 都已收尾（pOpen 为空）
    //      ⇒ 块结构完整，按正常块派发。外层没闭合（真被截断）时行为逐字不变。
    // ⚠️ outerEnd 必须**在这个 invoke 之后**（多块文本里，前一个块的 </calls> 不能给
    //    后一个残缺块背书）⇒ 三条件：外层闭合、闭合在块后、每个 parameter 都已收尾。
    const outerClosed = outerEnd > inv.start && pOpen === null;
    if (inv.name && !outerClosed) {
      out.truncated = true;
      out.blocks.push({ family: "dsml", name: inv.name || "?", span: [inv.start, src.length], args: null, kv: null, reason: "native_truncated" });
    } else if (inv.name) {
      out.outerClosed++;
      out.blocks.push({ family: "dsml", name: inv.name, span: [inv.start, outerEnd], args: null, kv: inv.kv, reason: "" });
    } else {
      // 隐式块（压根没有 invoke 行）：不是截断，参数可能已收全 ⇒ 交给唯一匹配反推
      out.blocks.push({ family: "dsml", name: "?", span: [inv.start, src.length], args: null, kv: inv.kv, reason: "native_no_name" });
    }
  }
  if (outerStart >= 0) {
    if (outerEnd > outerStart) out.spans.push([outerStart, outerEnd]);
    else { out.truncated = true; out.spans.push([outerStart, src.length]); }
  }
}

// ── ② Kimi K3：XTML 段 ─────────────────────────────────────────────────
//
// ⭐⭐ 依据（2026-12-07 把 moonshotai/Kimi-K3.1-Pro 整个仓库读完了，**不是**只看了文件头）：
//
// ① 渲染规则 —— encoding_k3.py（742 行，逐行核过）：
//    open  标签 = <|open|> + 标签名 + 每个属性 ` key="值"` + <|sep|>
//    close 标签 = <|close|> + 标签名 + <|sep|>
//    属性值转义只有两处：& → &amp;，" → &quot;
//    assistant 段顺序：think → response →（有 tool_calls 才）tools：
//      <|open|>tools<|sep|>
//        <|open|>call tool="名字" index="N"<|sep|>          （index 从 1 枚举）
//          每个参数：<|open|>argument key="k" type="t"<|sep|>值<|close|>argument<|sep|>
//            type ∈ boolean|null|number|string|object|array；string 的值是原样文本，
//            其它类型是 JSON 字面量（_xtml_value）
//          或（参数不是合法 JSON 对象时）整块：<|open|>json type="object"<|sep|>原文<|close|>json<|sep|>
//        <|close|>call<|sep|>
//      <|close|>tools<|sep|>
//
// ② ⭐⭐ 为什么解析必须**容忍残缺标记** —— tokenizer_config.json 的 added_tokens_decoder：
//      163586 <|end_of_msg|>  special = true
//      163587 <|open|>        special = **false**
//      163588 <|close|>       special = **false**
//      163589 <|sep|>         special = **false**
//    三个结构标记**都不是 special token** ⇒ 生成侧它们就是普通文本，模型完全可能吐成
//    少一个 `<`、多一根 `|`、或把属性收尾引号吞掉。encoding_k3.py 里的 `_control()`
//    只说明**渲染提示词**时可以把它们编成 token id，**不能**用来推断生成侧不会写坏
//    （我 2026-12-07 曾据此错判成「是平台把 token 转文本时弄坏」，无任何证据，已作废）。
//
// ③ 官方**没有解析器**：encoding_k3.py 只做渲染；kimi_k3_processor.py 的 decode/batch_decode
//    直接转发给 tokenizer；tokenizer_config.json 里没有 chat_template ⇒ 解析规则只能我们自己
//    按 ① 的文法写，并按 ② 对残缺标记做容忍。
//
// ④ 生产实证的两种坏法（kimi-k3.1-pro，trace 00:48:28 / 00:49:53 / 00:52:22）：
//    ① 分隔符写成 `|sep|>` / `||sep|>`（少 `<` / 多 `|`）
//    ② 属性值收尾引号被吞：`type="string<|sep|>`
//    只按 `<|sep|>` 精确匹配（或要求属性引号闭合）⇒ 整个 argument 开标签认不出 ⇒ 参数表为空
//    ⇒ 照样派发**空参数**调用 ⇒ 客户端报 `command: Missing key`（用户看到的是「opencode 突然不会工作」）。
//
// ⇒ 解析策略：「**标记 + 下一个分隔符**」扫描 —— 标记与分隔符各自容忍（`<` 可省、竖线 1~2 根），
//    属性用宽松正则（引号可缺）。另见 extractNativeCalls 里的两条安全网（参数取不到 / 必填缺失 ⇒ 拒绝派发）。
const XTML_MARK_RE = /<?\|{1,2}(open|close)\|{1,2}>/g;
const XTML_SEP_RE = /<?\|{1,2}sep\|{1,2}>/g;
const ATTR_LENIENT_RE =
  /([A-Za-z_][A-Za-z0-9_.-]*)[ \t]*=[ \t]*(?:"([^"]*)"?|'([^']*)'?|([^\s>]+))/g;

/** 宽松取属性：引号没闭合也认（实证 ②） */
function attrOfLenient(s: string, key: string): string {
  ATTR_LENIENT_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = ATTR_LENIENT_RE.exec(s)) !== null) {
    if (m[1] === key) {
      return unquote(m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] || "")));
    }
  }
  return "";
}

function unescapeAttr(v: string): string {
  return v.replace(/&quot;/g, '"').replace(/&amp;/g, "&");
}

function scanKimiXtml(src: string, out: Scan): void {
  XTML_MARK_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  let outerStart = -1;
  let outerEnd = -1;
  let seenCall = false;
  let cur: { name: string; start: number; kv: [string, string, string][]; json: string | null } | null = null;
  let argOpen: { key: string; type: string; start: number } | null = null;
  let jsonStart = -1;
  while ((m = XTML_MARK_RE.exec(src)) !== null) {
    const kind = m[1];
    const headStart = m.index + m[0].length;
    XTML_SEP_RE.lastIndex = headStart;
    const sm = XTML_SEP_RE.exec(src);
    if (!sm) {
      // 标记后面没有分隔符 ⇒ 这个标签认不出；正在调用里 ⇒ 判截断（半截命令不许执行）
      if (seenCall || cur || argOpen) out.truncated = true;
      break;
    }
    const head = src.slice(headStart, sm.index);
    const tagEnd = sm.index + sm[0].length;
    const nm = /^([A-Za-z_][A-Za-z0-9_]*)/.exec(head);
    if (!nm) { XTML_MARK_RE.lastIndex = tagEnd; continue; }
    const tag = nm[1];
    const attrs = head.slice(nm[0].length);
    // 跳过整个标签（属性值里可能出现标记样文本，别在里面再匹配一次）
    XTML_MARK_RE.lastIndex = tagEnd;
    if (kind === "open") {
      if (tag === "tools") {
        if (outerStart < 0) outerStart = m.index;
      } else if (tag === "call") {
        seenCall = true;
        if (cur) {
          out.truncated = true;
          out.blocks.push({ family: "kimi", name: cur.name || "?", span: [cur.start, src.length], args: null, kv: null, reason: "native_truncated" });
        }
        cur = { name: unescapeAttr(attrOfLenient(attrs, "tool")), start: m.index, kv: [], json: null };
        argOpen = null;
        jsonStart = -1;
      } else if (tag === "argument") {
        argOpen = { key: unescapeAttr(attrOfLenient(attrs, "key")), type: attrOfLenient(attrs, "type"), start: tagEnd };
      } else if (tag === "json") {
        jsonStart = tagEnd;
      }
      continue;
    }
    // close
    if (tag === "argument") {
      if (argOpen && cur) {
        cur.kv.push([argOpen.key, src.slice(argOpen.start, m.index), argOpen.type === "string" ? "true" : "false"]);
        argOpen = null;
      }
    } else if (tag === "json") {
      if (jsonStart >= 0 && cur) {
        cur.json = src.slice(jsonStart, m.index);
        jsonStart = -1;
      }
    } else if (tag === "call") {
      if (cur) {
        let args: PyDict | null = null;
        let reason = cur.name ? "" : "native_no_name";
        if (cur.json !== null) {
          const r = pyLoads(pyStrip(cur.json));
          if (r.ok && r.value instanceof PyDict) args = r.value;
          else reason = reason || "native_bad_args";
        }
        // ⛔ 安全网（2026-12-07 00:48:28 实证）：段里明明声明了 argument，却一个参数都没解析出来
        //    ⇒ **拒绝派发**。派发空参数调用只会让客户端报「command: Missing key」。
        if (!reason && args === null && cur.kv.length === 0
            && /argument[ \t]+key=/.test(src.slice(cur.start, tagEnd))) {
          reason = "native_bad_args";
        }
        out.blocks.push({ family: "kimi", name: cur.name || "?", span: [cur.start, tagEnd], args: args, kv: args ? null : cur.kv, reason: reason });
        cur = null;
        argOpen = null;
        jsonStart = -1;
      }
    } else if (tag === "tools") {
      outerEnd = tagEnd;
    }
  }
  if (!seenCall) return;
  noteFamily(out, "kimi");
  if (cur) {
    out.truncated = true;
    out.blocks.push({ family: "kimi", name: cur.name || "?", span: [cur.start, src.length], args: null, kv: null, reason: "native_truncated" });
  }
  if (outerStart >= 0) {
    if (outerEnd > outerStart) out.spans.push([outerStart, outerEnd]);
    else { out.truncated = true; out.spans.push([outerStart, src.length]); }
  }
}

// ── ③ GLM-5.x 与 ④ Qwen3.8：<tool_call> 块 ──────────────────────────────
//
// 依据（2026-12-07 实抓官方 chat_template.jinja）：
//   zai-org/GLM-5.3、GLM-5.2、GLM-5.3-Flash 三者一致：
//     <tool_call>{函数名}<arg_key>{键}</arg_key><arg_value>{值}</arg_value>…</tool_call>
//   Qwen/Qwen3.8-2.4T-A95B、Qwen3.8-Flash-Next、Qwen3.8-27B 三者一致：
//     <tool_call>
//     <function={函数名}>
//     <parameter={键}>
//     {值}
//     </parameter>
//     </function>
//     </tool_call>
//   ⚠️ 参数值都是**自由文本**（非字符串才 tojson）⇒ 不需要转义，正是协议 v2 想要的形状。
//   ⚠️ 别把 Qwen3.8 写成 <tool_call>{JSON} —— 那是更老版本的写法，官方模板里没有。
const TC_OPEN_RE = /<\u200b?tool_call\u200b?[ \t]*>/gi;
const TC_CLOSE_RE = /<\/\u200b?tool_call\u200b?[ \t]*>/i;
const GLM_PAIR_RE = /<arg_key\s*>([\s\S]*?)<\/arg_key\s*>\s*<arg_value\s*>([\s\S]*?)<\/arg_value\s*>/g;
const QWEN_FN_RE = /<function=([A-Za-z0-9_.\-]+)\s*>([\s\S]*?)<\/function\s*>/g;
const QWEN_PARAM_RE = /<parameter=([A-Za-z0-9_.\-]+)\s*>([\s\S]*?)<\/parameter\s*>/g;

function scanToolCallBlocks(src: string, out: Scan): void {
  TC_OPEN_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = TC_OPEN_RE.exec(src)) !== null) {
    const openStart = m.index;
    const openEnd = openStart + m[0].length;
    const rest = src.slice(openEnd);
    const cm = TC_CLOSE_RE.exec(rest);
    const body = cm ? rest.slice(0, cm.index) : rest;
    const blockEnd = cm ? openEnd + cm.index + cm[0].length : src.length;

    // ④ Qwen 方言：<function=名字> … </function>
    if (body.includes("<function=")) {
      QWEN_FN_RE.lastIndex = 0;
      let fm: RegExpExecArray | null;
      let any = false;
      while ((fm = QWEN_FN_RE.exec(body)) !== null) {
        any = true;
        const name = pyStrip(fm[1]);
        const kv: [string, string, string][] = [];
        QWEN_PARAM_RE.lastIndex = 0;
        let pm: RegExpExecArray | null;
        while ((pm = QWEN_PARAM_RE.exec(fm[2])) !== null) {
          kv.push([pyStrip(pm[1]), trimTagValue(pm[2]), "true"]);
        }
        out.blocks.push({
          family: "qwen",
          name: name || "?",
          span: [openEnd + fm.index, openEnd + fm.index + fm[0].length],
          args: null,
          kv: kv,
          reason: name ? "" : "native_no_name",
        });
      }
      noteFamily(out, "qwen");
      if (!any) {
        // 有 <function= 却没有闭合 ⇒ 截断（半截命令不许执行）
        out.truncated = true;
        out.blocks.push({ family: "qwen", name: "?", span: [openStart, src.length], args: null, kv: null, reason: "native_truncated" });
        break;
      }
      if (!cm) out.truncated = true;
      out.spans.push([openStart, blockEnd]);
      continue;
    }

    // ③ GLM 方言：函数名 + <arg_key>/<arg_value> 对
    GLM_PAIR_RE.lastIndex = 0;
    const pairs: [string, string, string][] = [];
    let pm2: RegExpExecArray | null;
    while ((pm2 = GLM_PAIR_RE.exec(body)) !== null) {
      pairs.push([pyStrip(pm2[1]), trimTagValue(pm2[2]), "true"]);
    }
    // ⛔ 完全没有 <arg_key 就不认（正文里提到 <tool_call> 不许误伤）；
    //    有 <arg_key 就算一对都没闭合也**要认** —— 否则截断的残片会被当正文漏给客户端
    //    （2026-12-07 判据 test_native_proto 5.1-5.3 抓到的真缺口）。
    if (!pairs.length && !body.includes("<arg_key")) continue;
    const nm = /^([A-Za-z0-9_.\-:]+)/.exec(pyStrip(body));
    const name = nm ? nm[1] : "";
    noteFamily(out, "glm");
    if (!cm) {
      out.truncated = true;
      out.blocks.push({ family: "glm", name: name || "?", span: [openStart, src.length], args: null, kv: null, reason: "native_truncated" });
      break;
    }
    out.blocks.push({
      family: "glm",
      name: name || "?",
      span: [openStart, blockEnd],
      args: null,
      kv: pairs,
      reason: !name ? "native_no_name" : (pairs.length ? "" : "native_bad_args"),
    });
  }
}

function scanAll(src: string): Scan {
  const out = newScan();
  if (!src) return out;
  if (src.includes("DSML")) {
    scanDsml(src, out);
  } else if (/<\/?(invoke|calls|function_call|function_calls)\b[^>]*>/i.test(src)) {
    // 没有 ｜DSML｜ 前缀，但有裸 <invoke>/<calls> ⇒ 容忍（不许静默丢）
    scanDsml(src, out, BARE_DSML_TAG_RE, false);
  }
  if (/<?\|{1,2}open\|{1,2}>/.test(src)) scanKimiXtml(src, out);
  if (src.includes("tool_call")) scanToolCallBlocks(src, out);
  return out;
}

/**
 * extractNativeCalls：把认出来的原生信封变成可派发的调用。
 * 认出来却派发不了 ⇒ blocked（调用方必须记 proto_broken，不许静默当正文）。
 */
export function extractNativeCalls(
  text: string,
  allowed: string[],
  specs: ToolSpecs,
  d: Record<string, any>,
): { calls: Call[]; blocked: { name: string; reason: string }[]; truncated: boolean; spans: [number, number][]; families: string[] } {
  const sc = scanAll(text || "");
  const calls: Call[] = [];
  const blocked: { name: string; reason: string }[] = [];
  const spans: [number, number][] = sc.spans.slice();
  const allow = allowed || [];
  for (const b of sc.blocks) {
    spans.push(b.span);
    if (b.reason) {
      // ⭐ 唯一能救的一类残缺：**工具名缺失、参数齐全**（上游丢了 invoke 行）。
      //   纪律：不许猜。只有「按参数名恰好唯一匹配一个工具」时才派，并留痕；
      //   0 个或多个候选 ⇒ 保持 blocked（宁可让上游重吐，也不派错的工具）。
      if (b.reason === "native_no_name" && b.kv && b.kv.length > 0) {
        const keys = b.kv.map((p) => p[0]);
        const cands: string[] = [];
        for (const nm of allow) {
          const sp = specs.get(nm);
          if (!sp) continue;
          if (sp.required.every((r) => keys.includes(r)) && keys.every((k) => sp.props.has(k))) {
            cands.push(nm);
          }
        }
        if (cands.length === 1) {
          const nm = cands[0];
          const sp2 = specs.get(nm)!;
          const a2 = new PyDict();
          let bad = false;
          for (const [k, raw, strFlag] of b.kv) {
            if (!k) { bad = true; break; }
            if (strFlag === "false") {
              const rr = pyLoads(pyStrip(raw));
              a2.set(k, (rr.ok ? (rr.value as PyVal) : raw) as PyVal);
            } else {
              a2.set(k, coerce(raw, sp2.props.get(k) || "any", d, nm + "." + k));
            }
          }
          if (!bad) {
            const miss = (sp2.required || []).filter((k) => !a2.has(k));
            if (miss.length) noteList(d, "native_missing_required", nm + ":" + miss.join(","));
            noteList(d, "native_name_inferred", "implicit:" + nm);
            calls.push([nm, pyDumps(a2)]);
            continue;
          }
        } else {
          noteList(d, "native_name_ambiguous", keys.join(",") + "=>" + (cands.join("|") || "-"));
        }
      }
      blocked.push({ name: b.name, reason: b.reason });
      continue;
    }
    if (!allow.includes(b.name)) { blocked.push({ name: b.name, reason: "name_rejected" }); continue; }
    const spec = specs.get(b.name) || { props: new Map<string, string>(), required: [] as string[] };
    let args: PyDict;
    if (b.args) {
      args = b.args;
    } else {
      args = new PyDict();
      for (const [k, raw, strFlag] of b.kv || []) {
        if (!k) { blocked.push({ name: b.name, reason: "native_no_arg_name" }); args = new PyDict(); break; }
        if (strFlag === "false") {
          const r = pyLoads(pyStrip(raw));
          args.set(k, (r.ok ? (r.value as PyVal) : raw) as PyVal);
        } else {
          args.set(k, coerce(raw, spec.props.get(k) || "any", d, b.name + "." + k));
        }
      }
    }
    // ⭐⭐ 2026-12-07 生产事故 50113（用户反馈「truncated; not executed」）：
    //    上游把调用块发**完整**了，只缺 description 这类纯展示用必填参数，
    //    旧逻辑把它和真截断混进同一个 blocked 出口 ⇒ index.ts 判 proto_broken
    //    ⇒ stream.ts 映射成 502「truncated; not executed」，整条对话不可用。
    //    知识库判据（ATLAS TROUBLESHOOTING）：空/缺参应给 per-tool 处理，
    //    而非截断重映射 ⇒ 按 schema 类型注入空默认值后**正常派发**，并留痕。
    const missing = (spec.required || []).filter((k) => !args.has(k));
    if (missing.length) {
      // ⛔ 不注入空默认值（那等于替上游编造参数），也不 blocked（形状是完整的）：
      //    只留痕，交给 usable.ts::unusableCalls + retry.ts 收口（原样重发一次）。
      noteList(d, "native_missing_required", b.name + ":" + missing.join(","));
    }
    calls.push([b.name, pyDumps(args)]);
  }
  // 纪律③：容忍了残缺就要留痕（别让「上游写残、我们猜对了」这件事消失）
  if (sc.abbrev > 0) noteList(d, "native_abbrev_close", String(sc.abbrev));
  // 纪律③：容忍了「上游不写 </invoke>」也要留痕（别让这次判决消失）
  if (sc.outerClosed > 0) noteList(d, "native_outer_closed", String(sc.outerClosed));
  // 纪律③：容忍了「漏写一侧竖线」也要留痕
  if (sc.oneSided > 0) noteList(d, "native_tag_onesided", String(sc.oneSided));
  return { calls: calls, blocked: blocked, truncated: sc.truncated, spans: spans, families: sc.families };
}

/**
 * stripNativeEnvelopes：只剥不派发（入站历史清洗用）。
 * ⛔ 纪律③：吞掉必须留痕 ⇒ 返回 n，调用方记进请求日志（native_stripped）。
 */
export function stripNativeEnvelopes(text: string): { out: string; n: number } {
  if (!text) return { out: text, n: 0 };
  // ⭐⭐ 2026-12-13 生产事故：上游退化输出 = **成片无名闭合标签** `</｜DSML｜>…`
  //   旧逻辑只剥「块 / 信封 span」，而只有闭合标签时**一个 span 都不产生**（没有 invoke、
  //   没有外层 <calls>）⇒ 返回 n=0、原样放行 ⇒ 垃圾回流上游（自我强化）。
  //   ⇒ 先塌陷成片孤立闭合标签，再走原有扫描；塌陷个数并入 n（纪律③：吞掉要能看见）。
  const cg = collapseStrayClosers(text);
  const src = cg.n > 0 ? cg.out : text;
  const sc = scanAll(src);
  if (!sc.spans.length && !sc.blocks.length) {
    return cg.n > 0 ? { out: src, n: cg.n } : { out: text, n: 0 };
  }
  const spans = sc.spans.concat(sc.blocks.map((b) => b.span));
  const sorted = spans.slice().sort((a, b) => a[0] - b[0]);
  let out = "";
  let pos = 0;
  for (const [s, e] of sorted) {
    if (s < pos) continue;
    out += src.slice(pos, s);
    pos = e;
  }
  out += src.slice(pos);
  return { out: out, n: spans.length + cg.n };
}
