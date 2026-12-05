// format.ts —— 日志层需要的 Python 格式化语义（%.1f / round(x,3) / int() / strftime）
//
// ⭐⭐ 三个必须自己写的：
//   ① `%.1f`：按**精确二进制值**四舍六入五成双（JS toFixed 是「五入」⇒ 1.25 会变 1.3，
//      Python 是 1.2）⇒ 用 BigInt 精确有理数实现
//   ② `round(x, 3)`：同样是精确值 + 银行家舍入（0.0005 → 0.001、2.675 → 2.67）
//   ③ `int(x or 0)`：字符串/布尔/浮点的强制转换与**逐字相同的报错**
import { PyDict, PyNum, type PyVal } from "../protocol/pyjson.ts";
import { pyRepr, pyStr, pyTruthy } from "../prompt/pystr.ts";

/** 带 Python 异常类名的错误（判据要逐字比对 `类型: 文案`） */
export class PyError extends Error {
  pyName: string;

  constructor(pyName: string, msg: string) {
    super(msg);
    this.pyName = pyName;
  }
}

/** Python type(x).__name__（对 json.loads 出来的值） */
export function pyTypeName(v: PyVal | undefined): string {
  if (v === null || v === undefined) return "NoneType";
  if (v === true || v === false) return "bool";
  if (typeof v === "string") return "str";
  if (Array.isArray(v)) return "list";
  if (v instanceof PyDict) return "dict";
  if (v instanceof PyNum) return v.isFloat ? "float" : "int";
  return "object";
}

/** 把 |x| 精确拆成 num/den（den = 2^k） */
function exactRational(a: number): { num: bigint; den: bigint } {
  const buf = new ArrayBuffer(8);
  const dv = new DataView(buf);
  dv.setFloat64(0, a);
  const hi = dv.getUint32(0);
  const lo = dv.getUint32(4);
  const exp = (hi >>> 20) & 0x7ff;
  let frac = (BigInt(hi & 0xfffff) << 32n) | BigInt(lo);
  if (exp === 0) return { num: frac, den: 1n << 1074n }; // 0 / 次正规数
  frac |= 1n << 52n;
  const e = exp - 1075;
  if (e >= 0) return { num: frac << BigInt(e), den: 1n };
  return { num: frac, den: 1n << BigInt(-e) };
}

/** 把 |x| * 10^digits 按银行家舍入取整 */
function roundScaledHalfEven(a: number, digits: number): bigint {
  const { num, den } = exactRational(a);
  const n = num * 10n ** BigInt(digits);
  let q = n / den;
  const r = n % den;
  const twice = r * 2n;
  if (twice > den) q += 1n;
  else if (twice === den && q % 2n !== 0n) q += 1n;
  return q;
}

/** Python `"%.1f" % x`（精确值 + 五成双） */
export function pyFixed1(x: number): string {
  if (Number.isNaN(x)) return "nan";
  if (!Number.isFinite(x)) return x > 0 ? "inf" : "-inf";
  const neg = x < 0 || Object.is(x, -0);
  const q = roundScaledHalfEven(Math.abs(x), 1); // 单位：0.1
  const ip = q / 10n;
  const fp = q % 10n;
  return (neg ? "-" : "") + ip.toString() + "." + fp.toString();
}

/** Python `round(x, digits)` ⇒ float */
export function pyRoundTo(x: number, digits: number): number {
  if (!Number.isFinite(x)) return x;
  const neg = x < 0 || Object.is(x, -0);
  const q = roundScaledHalfEven(Math.abs(x), digits);
  const s = q.toString().padStart(digits + 1, "0");
  const head = digits === 0 ? s : s.slice(0, s.length - digits);
  const tail = digits === 0 ? "" : "." + s.slice(s.length - digits);
  return Number((neg ? "-" : "") + head + tail);
}

/** Python `int(s)`：严格，失败报 `invalid literal for int() with base 10: <repr>` */
export function pyIntFromStr(s: string): bigint {
  const t = s.replace(/^[\s\u001c-\u001f\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/, "")
    .replace(/[\s\u001c-\u001f\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/, "")
    .replace(/_/g, "");
  if (!/^[+-]?\d+$/.test(t)) {
    throw new PyError("ValueError", "invalid literal for int() with base 10: " + pyRepr(s));
  }
  return BigInt(t);
}

/** Python `int(x or 0)` ⇒ bigint（任意精度） */
export function pyIntOrZero(v: PyVal | undefined): bigint {
  if (!pyTruthy(v)) return 0n;
  if (v === true) return 1n;
  if (typeof v === "string") return pyIntFromStr(v);
  if (v instanceof PyNum) {
    if (!v.isFloat) return BigInt(v.raw);
    const f = Number(v.raw);
    if (Number.isNaN(f)) throw new PyError("ValueError", "cannot convert float NaN to integer");
    if (!Number.isFinite(f)) {
      throw new PyError("OverflowError", "cannot convert float infinity to integer");
    }
    return BigInt(Math.trunc(f));
  }
  throw new PyError(
    "TypeError",
    "int() argument must be a string, a bytes-like object or a real number, not '" +
      pyTypeName(v) + "'",
  );
}

/** Python `x / 1000.0` 里的隐式 float 化（字符串/容器 ⇒ TypeError） */
export function pyAsFloat(v: PyVal | undefined): number {
  if (v === true) return 1;
  if (v === false) return 0;
  if (v instanceof PyNum) return v.isFloat ? Number(v.raw) : Number(BigInt(v.raw));
  throw new PyError(
    "TypeError",
    "unsupported operand type(s) for /: '" + pyTypeName(v) + "' and 'float'",
  );
}

/** Python `_scale(n)`：199670 ⇒ "20.0万" */
export function pyScale(v: PyVal | undefined): string {
  const n = pyIntOrZero(v);
  if (n >= 10000n) return pyFixed1(Number(n) / 10000) + "万";
  return n.toString();
}

/** Python `time.strftime("%H:%M:%S")`（本地时区；秒向下取整） */
export function pyStrftimeHms(epochSec: number): string {
  const d = new Date(Math.floor(epochSec) * 1000);
  const p = (n: number): string => String(n).padStart(2, "0");
  return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
}

export { pyStr, pyRepr, pyTruthy };
