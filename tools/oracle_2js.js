#!/usr/bin/env node
/**
 * oracle_2js.js —— 浏览器 oracle 的**本地替代**：在 Node 的 VM sandbox 里
 * 跑**真的** base2.upstream.example.com/js/2.js，直接看它的源码、让它算 secretStr。
 *
 * 为什么需要这个：
 *   2.js 是混淆过的单文件（字符串表 + 数组轮转 IIFE），而且依赖 crypto-js
 *   的 UMD 全局分支 —— 直接 `require` 会因为 `require('./core.min')` 失败。
 *   ⇒ 在 vm.createContext 里**模拟浏览器**：window/self/globalThis 自指、
 *   document/$ 打桩、**不提供 module/exports** ⇒ crypto-js 走全局分支。
 *
 * 用法：
 *   node tools/oracle_2js.js dump                 # 打印 yxyz/labc/aesUtil 真源码
 *   node tools/oracle_2js.js secret '<JSON明文>'  # 用真 2.js 算 secretStr
 *   node tools/oracle_2js.js key                  # 打印解出来的 AES 密钥 cKey
 *
 * ⚠️ 需要先下载 2.js：
 *   curl -o /tmp/2.js https://base2.upstream.example.com/js/2.js
 *   （或设环境变量 PM_2JS=/path/to/2.js）
 */
const fs = require('fs');
const vm = require('vm');

const JS_PATH = process.env.PM_2JS || '/tmp/2.js';
if (!fs.existsSync(JS_PATH)) {
  console.error(`找不到 2.js：${JS_PATH}\n` +
    `先下载：curl -o ${JS_PATH} https://base2.upstream.example.com/js/2.js`);
  process.exit(2);
}
const src = fs.readFileSync(JS_PATH, 'utf8');

/** 模拟浏览器的 sandbox */
function makeSandbox() {
  const sandbox = {
    console, setTimeout, clearTimeout, setInterval, clearInterval,
    navigator: { userAgent: 'node' },
    location: { href: 'https://upstream-web.upstream.example.com/' },
    document: {
      createElement: () => ({ style: {}, setAttribute() {}, appendChild() {} }),
      head: { appendChild() {} }, querySelector: () => null,
      cookie: '', addEventListener() {},
    },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  };
  sandbox.window = sandbox; sandbox.self = sandbox; sandbox.globalThis = sandbox;
  // $ 打桩：has 接口返回固定 sl
  const ajaxStub = (opts) => {
    if (opts && opts.success) opts.success({ rt: { sl: process.env.PM_SL || '' } });
    return { done() {}, fail() {}, always() {} };
  };
  sandbox.$ = ajaxStub; sandbox.$.ajax = ajaxStub;
  sandbox.$.get = ajaxStub; sandbox.$.post = ajaxStub;
  const ctx = vm.createContext(sandbox);
  vm.runInContext(src, ctx, { filename: '2.js' });
  return ctx;
}

const cmd = process.argv[2] || 'dump';
const ctx = makeSandbox();

if (cmd === 'dump') {
  const out = vm.runInContext(`(function(){
    return {
      yxyz: String(yxyz),
      labc: String(labc),
      aesUtilEncrypt: String(aesUtil.encrypt),
      aesUtilDecrypt: String(aesUtil.decrypt),
      rsaUtilEncrypt: String(rsaUtil.encrypt),
      rsaUtilDecrypt: String(rsaUtil.decrypt),
      rsaUtilGenKeyPair: String(rsaUtil.genKeyPair),
      aesIvHex: String(aesUtil.iv),
    };
  })()`, ctx);
  for (const [k, v] of Object.entries(out)) {
    console.log('===== ' + k + ' =====');
    console.log(v);
    console.log();
  }
} else if (cmd === 'key' || cmd === 'secret') {
  // 需要 sl（labc(6) 的返回值）：可用 PM_SL 环境变量，或自己从 has 接口取
  const sl = process.env.PM_SL || '';
  if (!sl) {
    console.error('需要 sl：\n' +
      '  export PM_SL=$(python3 -c "import polymas_crypto as p,sys;' +
      'print(p.fetch_enc_blob(lambda u: __import__(\'urllib.request\',fromlist=[\'x\'])' +
      '.urlopen(u).read().decode(), 6))")\n' +
      '  node tools/oracle_2js.js ' + cmd + ' \'"<JSON明文>"\'');
    process.exit(2);
  }
  const plain = process.argv[3] || '{"courseId":"2102376296069148672"}';
  // ⚠️ PRE=1 时**先**手动调一次 rsaUtil.decrypt —— 对照实验用：
  //    证据：多这一次调用会让后面的 yxyz 产出**不一样的密文**
  //    （⇒ JSEncrypt 的 thisKeyPair / parseKey 有状态，别乱碰）
  const pre = process.env.PM_PRE === '1';
  const out = vm.runInContext(`(function(){
    const kp = rsaUtil.genKeyPair();
    let obj = null, plainText = null;
    ${pre ? `
    rsaUtil.thisKeyPair.setPrivateKey(kp.publicKey);
    const ret0 = rsaUtil.decrypt(${JSON.stringify(sl)}, kp.publicKey);
    obj = (typeof ret0 === 'string') ? JSON.parse(ret0) : ret0;
    plainText = JSON.stringify(obj);
    ` : ''}
    const secret = yxyz(${JSON.stringify(plain)}, ${JSON.stringify(sl)});
    return { aesKeyUsedByYxyz: String(aesUtil.key),
             cKeySeenManually: obj ? obj.cKey : null,
             plain: plainText, secret };
  })()`, ctx);
  console.log(JSON.stringify(out, null, 1));
} else {
  console.error('用法：node tools/oracle_2js.js [dump|key|secret <明文>]');
  process.exit(2);
}
