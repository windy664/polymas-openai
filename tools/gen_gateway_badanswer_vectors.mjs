#!/usr/bin/env node
// tools/gen_gateway_badanswer_vectors.mjs
//
// gateway/badanswer 层（92 行）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps } from "../src/protocol/pyjson.ts";
import * as b from "../src/gateway/badanswer.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/gateway_badanswer_vectors.json", import.meta.url);

const HTML = [
  "", "abc", "  abc  ", "<p>abc</p>", "<div>甲</div><li>乙</li><tr>丙</tr>",
  "a<br>b", "a<br/>b", "a<br />b", "a<BR>b", "a<BR/>b",
  "<span class=\"x\">文字</span>", "a < b", "a <b c", "<>x",
  "&nbsp;a&nbsp;", "&amp;&lt;&gt;", "<p>&nbsp;</p>", "<p>\n甲\n</p>",
  "甲<p>乙</p>丙", "<script>1</script>", "</p>", "</div>",
];
const stripHtml = HTML.map((s) => ({ input: s, expect: b.stripHtml(s) }));

const EMPTY = ["", "   ", "\t\n", "<p></p>", "<br>", "&nbsp;", "&nbsp; \n", "x",
  "\uFEFF", "\u0085", "\u3000", "<p>\uFEFF</p>", "\u200b"];
const isEmptyAnswer = EMPTY.map((s) => ({ input: s, expect: b.isEmptyAnswer(s) }));

const ERR = [
  '{"error":"x"}', '{"error":null}', '{"errorx":1}', '{}', '[]', 'null',
  '{"a":1,"error":2}', 'not json', '{"error":NaN}', 'NaN', '"error"',
  '  {"error":1}  ',
];
const isErrorObject = ERR.map((s) => ({ input: s, expect: b.isErrorObject(s) }));

const REFUSAL = [
  "我无法回答", "我不能", "抱歉，我不能帮你", "<p>无法提供</p>",
  "这超出我的能力范围", "课程范围外的问题", "我不太确定这个问题",
  "我无法回答，也无法提供", "正常回答", "",
];
const isRefusal = REFUSAL.map((s) => ({ input: s, expect: b.isRefusal(s) }));

const ECHO = [
  ["abcdefg", "abcdefg"],
  ["abcdef", "abcdef"],
  ["abcdefg", "abcdef"],
  ["abcdefgh", "abcdefghi"],
  ["<p>abcdefg</p>", "abcdefg"],
  ["abcdefg", "<p>abcdefg</p>"],
  ["😀😀😀😀😀😀😀", "😀😀😀😀😀😀😀"],
  ["", ""],
  ["abcdefg", "abcdefg "],
];
const isEcho = ECHO.map(([a, p]) => ({ answer: a, prompt: p, expect: b.isEcho(a, p) }));

const DEGEN = ["", "   ", "!!!", "。。。", "  \n ", "中文", "abc", "123",
  "!!!中文", "a_b", "🙂", "🙂中文", "<p>!!!</p>", "０１２", "١٢٣"];
const isDegenerate = DEGEN.map((s) => ({ input: s, expect: b.isDegenerate(s) }));

const PERSONA = [
  "我是你的助手", "作为你的老师", "作为一位助手", "我是您的学生",
  "作为您的助手？", "作为您的助手?", "作为您的助手。",
  "作为您的助手" + "很".repeat(120), "正常回答", "我是你的" + "啊".repeat(100),
  "<p>我是你的助手</p>",
];
const isPersonaTakeover = PERSONA.map((s) => ({ input: s, expect: b.isPersonaTakeover(s) }));

const BAD = [
  ["", "问"], ["<p></p>", "问"], ['{"error":1}', "问"], ["我无法回答", "问"],
  ["abcdefg", "abcdefg"], ["!!!", "问"], ["我是你的助手", "问"], ["正常回答", "问"],
  ["作为您的助手？", "问"], ["你好，这是正常回答", "问"],
];
const isBadAnswer = BAD.map(([a, p]) => ({ answer: a, prompt: p, expect: b.isBadAnswer(a, p) }));

const doc = {
  stripHtml, isEmptyAnswer, isErrorObject, isRefusal, isEcho,
  isDegenerate, isPersonaTakeover, isBadAnswer,
};
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try {
    disk = readFileSync(OUT, "utf8");
  } catch (e) {
    console.error("missing " + OUT.pathname);
    process.exit(1);
  }
  if (disk !== body) {
    console.error("gateway_badanswer 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error(
  "groups: stripHtml=" + stripHtml.length + " empty=" + isEmptyAnswer.length +
  " errorObject=" + isErrorObject.length + " refusal=" + isRefusal.length +
  " echo=" + isEcho.length + " degenerate=" + isDegenerate.length +
  " persona=" + isPersonaTakeover.length + " bad=" + isBadAnswer.length,
);
