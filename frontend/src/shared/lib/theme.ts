/**
 * The design tokens of docs/design.md. Each token becomes a CSS variable `--ui-<name>`
 * on <html>, which src/index.css hands to Tailwind (`bg-surface`, `text-muted`…).
 */

const dark = {
  background: "#0F1014",
  surface: "#1D2029",
  raised: "#292D3A",
  border: "#444B5E",
  outline: "#5E677D",
  text: "#FFFFFF",
  muted: "#B3BAC8",
  primary: "#0A6CFF",
  "on-primary": "#FFFFFF",
  link: "#7CB8FF",
  plus: "#5CF598",
  "plus-bg": "#083D20",
  "plus-border": "#1FC662",
  minus: "#FFA199",
  "minus-bg": "#561512",
  "minus-border": "#FF5246",
  unknown: "#FFCB3D",
  "unknown-bg": "#0F1014",
  "unknown-border": "#D99A1C",
  "status-green": "#2BE07A",
  "status-orange": "#FFCB3D",
  "status-red": "#FF6B61",
  score: "#2E86FF",
  selected: "#14264A",
};

export type Token = keyof typeof dark;
export type ThemeName = "dark" | "light";

/** The light theme keeps the dark theme's hues. */
const light: Record<Token, string> = {
  background: "#EDF2FB",
  surface: "#FFFFFF",
  raised: "#E3EBF9",
  border: "#BFCDE6",
  outline: "#8FA3C7",
  text: "#0F1014",
  muted: "#4A5468",
  primary: "#0A6CFF",
  "on-primary": "#FFFFFF",
  link: "#0650C4",
  plus: "#075F2C",
  "plus-bg": "#C9F7DA",
  "plus-border": "#1FC662",
  minus: "#A3180F",
  "minus-bg": "#FFDAD6",
  "minus-border": "#FF5246",
  unknown: "#6E4A00",
  "unknown-bg": "#FFF0C2",
  "unknown-border": "#F0A900",
  "status-green": "#1FC662",
  "status-orange": "#F0A900",
  "status-red": "#E0443C",
  score: "#0A6CFF",
  selected: "#FFFFFF",
};

export const themes: Record<ThemeName, Record<Token, string>> = { dark, light };

/** Every text token, on every background it is drawn on: each pair needs 4.5:1. */
export const textPairs: [Token, Token][] = [
  ["text", "background"],
  ["text", "surface"],
  ["text", "raised"],
  ["muted", "background"],
  ["muted", "surface"],
  ["muted", "raised"],
  ["link", "background"],
  ["link", "surface"],
  ["link", "raised"],
  ["on-primary", "primary"],
  ["plus", "plus-bg"],
  ["minus", "minus-bg"],
  ["unknown", "unknown-bg"],
  ["plus", "surface"],
  ["minus", "surface"],
  ["unknown", "surface"],
  ["text", "selected"],
  ["muted", "selected"],
  ["link", "selected"],
  ["unknown", "selected"],
];

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const channel = parseInt(hex.slice(i, i + 2), 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** The WCAG 2 contrast ratio of two `#RRGGBB` colors, from 1 to 21. */
export function contrast(a: string, b: string): number {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (light + 0.05) / (dark + 0.05);
}

export function applyTheme(name: ThemeName, root: HTMLElement): void {
  root.dataset.theme = name;
  root.style.colorScheme = name;
  for (const [token, value] of Object.entries(themes[name])) {
    root.style.setProperty(`--ui-${token}`, value);
  }
}
