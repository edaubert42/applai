import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { contrast, textPairs, themes, type Token } from "./theme";

const DARK: Record<Token, string> = {
  background: "#0F1014", surface: "#1D2029", raised: "#292D3A", border: "#444B5E", outline: "#5E677D",
  text: "#FFFFFF", muted: "#B3BAC8", primary: "#0A6CFF", "on-primary": "#FFFFFF", link: "#7CB8FF",
  plus: "#5CF598", "plus-bg": "#083D20", "plus-border": "#1FC662",
  minus: "#FFA199", "minus-bg": "#561512", "minus-border": "#FF5246",
  unknown: "#FFCB3D", "unknown-bg": "#0F1014", "unknown-border": "#D99A1C",
  "status-green": "#2BE07A", "status-orange": "#FFCB3D", "status-red": "#FF6B61",
  score: "#2E86FF", selected: "#14264A",
};
const LIGHT: Record<Token, string> = {
  background: "#EDF2FB", surface: "#FFFFFF", raised: "#E3EBF9", border: "#BFCDE6", outline: "#8FA3C7",
  text: "#0F1014", muted: "#4A5468", primary: "#0A6CFF", "on-primary": "#FFFFFF", link: "#0650C4",
  plus: "#075F2C", "plus-bg": "#C9F7DA", "plus-border": "#1FC662",
  minus: "#A3180F", "minus-bg": "#FFDAD6", "minus-border": "#FF5246",
  unknown: "#6E4A00", "unknown-bg": "#FFF0C2", "unknown-border": "#F0A900",
  "status-green": "#1FC662", "status-orange": "#F0A900", "status-red": "#E0443C",
  score: "#0A6CFF", selected: "#FFFFFF",
};

describe("the design tokens", () => {
  it("hold the values of docs/design.md in both themes", () => {
    expect(themes).toEqual({ dark: DARK, light: LIGHT });
  });

  it("are checked for every text drawn on the selected offer's row", () => {
    for (const text of ["text", "muted", "link", "unknown"]) expect(textPairs).toContainEqual([text, "selected"]);
  });

  it("are the night theme's in the extension's popup.css, hand-written colours included", () => {
    const popup = readFileSync(resolve("../extension/popup.css"), "utf8");
    const copied = [...(/:root\s*\{([^}]*)\}/.exec(popup)?.[1] ?? "").matchAll(/--([\w-]+):\s*(#[0-9a-f]{6});/gi)];

    expect(copied.length).toBeGreaterThanOrEqual(19);
    for (const [, token, value] of copied) {
      expect([token, value!.toUpperCase()]).toEqual([token, themes.dark[token as Token]]);
    }
    expect(popup).toContain(`box-shadow: 0 0 0 3px ${themes.dark["status-green"].toLowerCase()}33;`);
    expect(popup).toContain(`.block.warn { border-color: ${themes.dark["unknown-border"].toLowerCase()};`);
  });

  it("compute the WCAG contrast ratio", () => {
    expect(contrast("#000000", "#FFFFFF")).toBeCloseTo(21, 5);
    expect(contrast("#777777", "#777777")).toBeCloseTo(1, 5);
  });

  for (const [themeName, tokens] of Object.entries(themes)) {
    for (const [text, background] of textPairs) {
      it(`give ${text} on ${background} a contrast of at least 4.5:1 in the ${themeName} theme`, () => {
        expect(contrast(tokens[text], tokens[background])).toBeGreaterThanOrEqual(4.5);
      });
    }
  }
});
