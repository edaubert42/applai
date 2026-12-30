import { spawnSync } from "node:child_process";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

interface Result {
  filePath: string;
  messages: { ruleId: string | null }[];
}

function lint(args: string[], input?: string) {
  const run = spawnSync("npm", ["run", "--silent", "lint", "--", "--format", "json", ...args], {
    cwd: resolve(__dirname, ".."),
    encoding: "utf8",
    input,
    maxBuffer: 64 * 1024 * 1024,
  });
  return { status: run.status, results: JSON.parse(run.stdout) as Result[] };
}

// Lints `code` as if it were the file `path`, without writing it to the tree.
function lintAs(path: string, code: string) {
  const { status, results } = lint(["--stdin", "--stdin-filename", path], code);
  return { status, rules: results.flatMap((r) => r.messages.map((m) => m.ruleId)) };
}

describe("npm run lint and a lost space", { timeout: 60_000 }, () => {
  it("fails on an object property written without a space in extension/", () => {
    expect(lintAs("extension/probe.js", "export const wait = { until:Date.now() };\n")).toEqual({
      status: 1,
      rules: ["key-spacing"],
    });
  });

  it("fails on an import written without spaces in its braces in frontend/src/", () => {
    const code =
      'import RoundButton, {orGone}from "./RoundButton";\nexport default [RoundButton, orGone];\n';
    const { status, rules } = lintAs("frontend/src/sent/probe.tsx", code);
    expect(status).toBe(1);
    expect(new Set(rules)).toEqual(new Set(["object-curly-spacing"]));
  });

  it.each(["frontend/src/probe.ts", "extension/probe.js"])(
    "fails on a list written without a space in %s",
    (path) => {
      expect(lintAs(path, "const a = 1;\nexport const list = [a,a];\n")).toEqual({
        status: 1,
        rules: ["comma-spacing"],
      });
    },
  );

  it("reads both trees and passes on them", () => {
    const { status, results } = lint([]);
    const reported = results.filter((r) => r.messages.length > 0);
    expect(reported).toEqual([]);
    expect(status).toBe(0);
    const read = results.map((r) => r.filePath);
    expect(read).toContain(resolve(__dirname, "../../extension/send.js"));
    expect(read).toContain(resolve(__dirname, "App.tsx"));
  });
});
