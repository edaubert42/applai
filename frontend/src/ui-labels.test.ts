import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import fr from "./locales/fr.json";

// tools/screenshot.py and tools/demo_gif.py find the screen's texts by these labels. Each one is
// a regular expression, matched without regard to case like Playwright matches a text.
const tools: Record<string, Record<string, string>> = JSON.parse(
  readFileSync(resolve(__dirname, "../../tools/ui_labels.json"), "utf8"),
);
const values = Object.values(fr);

const missing = (labels: Record<string, string>) =>
  Object.entries(labels)
    .filter(([, label]) => !values.some((value) => new RegExp(label, "i").test(value)))
    .map(([name, label]) => `${name}: ${label}`);

describe("the labels of the screenshot and demo GIF tools", () => {
  it("name the two tools", () => {
    expect(Object.keys(tools).sort()).toEqual(["demo_gif", "screenshot"]);
  });

  it.each(Object.keys(tools))("%s: every label is a value of the French locale", (tool) => {
    expect(missing(tools[tool] ?? {})).toEqual([]);
  });

  it("reports a label that matches no value of the French locale", () => {
    expect(missing({ back: "Retour", gone: "Un libellé renommé" })).toEqual([
      "gone: Un libellé renommé",
    ]);
  });
});
