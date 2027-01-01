import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { managerCodes, managerText, managerOption } from "./manager-messages";

const root = resolve(process.cwd(), "../backend/aegisflow");
const files = [
  "manager/cycle.py",
  "manager/decide.py",
  "manager/ticket.py",
  "manager/carry_out.py",
  "manager/cases.py",
  "manager/question.py",
  "ask_manager/provider.py",
];
const codes = new Set([
  "manager_question",
  "manager_no_choice",
  "stopped",
  "approval_scope",
  "approval_required",
  "split",
  "security_high",
]);
for (const file of files) {
  const source = readFileSync(resolve(root, file), "utf8");
  for (const match of source.matchAll(/(?:\bcode\s*=\s*|\bHalt\(\s*)["']([a-z_]+)["']/g)) codes.add(match[1]);
  for (const match of source.matchAll(/\b(?:ticket|question), code = None, ["']([a-z_]+)["']/g))
    codes.add(match[1]);
}

const errorKinds = readFileSync(resolve(root, "contracts/entities.py"), "utf8")
  .split("class ErrorKind")[1]
  .split("class Request(")[0];
for (const match of errorKinds.matchAll(/= "([a-z_]+)"/g)) codes.add(match[1]);
for (const file of [
  "claim.py",
  "schedule.py",
  "recovery.py",
  "relay.py",
  "agent_runtime.py",
  "quota_wait.py",
]) {
  const source = readFileSync(resolve(root, "orchestration", file), "utf8");
  for (const match of source.matchAll(/\bblock_request\(\s*conn,\s*\w+,\s*"([a-z_]+)"/g)) codes.add(match[1]);
}

describe.each(["en", "vi"] as const)("server stop codes in %s", (locale) => {
  it.each([...codes])("has words for %s", (code) => {
    expect(managerCodes).toHaveProperty(code);
    expect(managerText(code, locale)).not.toBe(code);
  });
});
it("keeps untrusted free text and unknown codes literal", () => {
  expect(managerText("<img src=x>", "en")).toBe("<img src=x>");
  expect(managerText("future_stop", "vi")).toBe("future_stop");
  const option = { id: "retry", label: "<b>retry</b>", effect: "retry" };
  expect(managerOption(option, "en")).toBe(option);
});

const fixed = readFileSync(resolve(root, "manager/question.py"), "utf8")
  .split("_FIXED = (")[1]
  .split("\n_LIMIT")[0];
const optionIds = [...fixed.matchAll(/"id": "([a-z_]+)"/g)].map((match) => match[1]);
describe.each(["en", "vi"] as const)("server fixed options in %s", (locale) => {
  it.each(optionIds)("has a label and effect for %s", (id) => {
    const text = managerOption({ id, label: id, effect: id }, locale);
    expect(text.label).not.toBe(id);
    expect(text.effect).not.toBe(id);
    expect(text.label.length).toBeGreaterThan(0);
    expect(text.effect.length).toBeGreaterThan(0);
  });
});
