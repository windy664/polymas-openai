// tools/ts_desc_trigger_probe.mjs —— tools/test_desc_trigger.py 的探针。
// 打印**当前 env** 下 tool_instructions(tools) 的原文；期望值全部硬编码在 py 判据里（纪律①）。
import { toolInstructions } from "../src/prompt/instructions.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const TODO_DESC = "Create and update a todo list for the current session. The user sees it as your working plan.\n\nUse it proactively when a task has 3 or more distinct steps, or when the user gives several tasks or asks for a todo list. Skip it for a single simple task or a purely conversational request. When in doubt, use it.";

const QUESTION_DESC = "Use this tool when you need to ask the user questions during execution. This allows you to:\n1. Gather user preferences or requirements\n2. Clarify ambiguous instructions\n3. Get decisions on implementation choices as you work\n4. Offer choices to the user about what direction to take.";

const TOOLS = [
  { type: "function", function: { name: "todowrite", description: TODO_DESC,
    parameters: { type: "object", properties: { todos: { type: "string" } }, required: ["todos"] } } },
  { type: "function", function: { name: "question", description: QUESTION_DESC,
    parameters: { type: "object", properties: { questions: { type: "string" } }, required: ["questions"] } } },
  { type: "function", function: { name: "read", description: "Read a file from disk.",
    parameters: { type: "object", properties: { path: { type: "string" } }, required: ["path"] } } }
];

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) {
  process.stderr.write("tools JSON 解析失败\n");
  process.exit(3);
}
process.stdout.write(toolInstructions(parsed.value));