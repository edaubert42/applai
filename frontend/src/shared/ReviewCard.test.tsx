import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { compile } from "tailwindcss";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aCard, fakeApi, reviewRoutes } from "../fake-api";
import fr from "../locales/fr.json";
import { Logo } from "./ReviewCard";

// Vitest empties CSS imports, so the stylesheets are read from disk; tests run from frontend/.
const tailwind = createRequire(resolve("package.json")).resolve("tailwindcss/index.css");

/** The CSS that the app's own stylesheet generates for these classes. */
async function cssFor(classes: string[]): Promise<string> {
  const compiler = await compile(await readFile(resolve("src/index.css"), "utf8"), {
    loadStylesheet: async () => ({ path: tailwind, base: "", content: await readFile(tailwind, "utf8") }),
  });
  return compiler.build(classes);
}

/** What one of the app's own classes generates, on one line. */
async function rulesOf(name: string): Promise<string | undefined> {
  const css = await cssFor([name]);
  return /@layer utilities \{(.*?)\}\s*@layer/s.exec(css)?.[1]?.replace(/\s+/g, " ").trim();
}

afterEach(() => vi.unstubAllGlobals());

async function openOffers() {
  fakeApi(reviewRoutes({ to_review: [aCard(), aCard({ id: 2, title: "Développeuse web" })] }));
  render(<App />);
  await screen.findByRole("article");
}

const button = (name: string | RegExp) => screen.getByRole("button", { name });

describe("a company's logo", () => {
  it("sits on a white tile, so a transparent logo reads on the dark card", async () => {
    const { container } = render(<Logo card={{ company: "Acme Robotics", logo: "acme-robotics.png" }} className="" />);
    const classes = [...(container.querySelector("img")?.classList ?? [])];

    expect(await cssFor(classes)).toMatch(/background-color:\s*#fff\b/);
  });

  it("loads once it comes near the screen, off the page's own thread", () => {
    const { container } = render(<Logo card={{ company: "Acme Robotics", logo: "acme-robotics.png" }} className="" />);
    const image = container.querySelector("img");

    expect([image?.getAttribute("loading"), image?.getAttribute("decoding")]).toEqual(["lazy", "async"]);
  });
});

describe("the blue pills", () => {
  it("share one gradient and its shadow by theme, left off a disabled button", async () => {
    expect(await rulesOf("blue-pill")).toBe(
      ".blue-pill:not(:disabled) { color: var(--ui-on-primary); background-image: linear-gradient(#0A6CFF, #0056D6); " +
        'box-shadow: 0 3px 8px -4px #0A6CFF66; [data-theme="dark"] & { box-shadow: inset 0 1px 0 #7CB8FF55, 0 2px 8px -3px #0A6CFF66; } }',
    );
  });

  it("are the current page and view, « Chercher les offres », « Intéressé », a chosen reason and « Enregistrer »", async () => {
    await openOffers();

    expect(button(fr["nav.review"]).classList).toContain("blue-pill");
    expect(screen.getByRole("tab", { selected: true }).classList).toContain("blue-pill");
    expect((await screen.findByRole("button", { name: fr["scan.button"] })).classList).toContain("blue-pill");
    expect(button(fr["card.interested"]).classList).toContain("blue-pill");

    fireEvent.click(button(fr["card.notInterested"]));
    const save = button(fr["decline.save"]);
    expect(save.matches(":disabled")).toBe(true);
    expect(save.classList).toContain("disabled:bg-raised");
    const reason = button(new RegExp(fr["reason.salary"]));
    expect(reason.classList).not.toContain("blue-pill");
    fireEvent.click(reason);
    expect(reason.classList).toContain("blue-pill");
    expect(save.matches(":disabled")).toBe(false);
    expect(save.classList).toContain("blue-pill");
  });

  it("are the current settings section and settings option", async () => {
    await openOffers();
    fireEvent.click(button(fr["nav.settings"]));

    const sections = screen.getByRole("navigation", { name: fr["settings.sections"] });
    expect(within(sections).getByRole("button", { current: true }).classList).toContain("blue-pill");
    for (const option of screen.getAllByRole("button", { pressed: true })) {
      expect(option.classList).toContain("blue-pill");
    }
    expect(button(fr["theme.light"]).classList).not.toContain("blue-pill");
  });
});

describe("the light on the Offers screen", () => {
  it("glows around the selected row at night and shades it blue by day", async () => {
    await openOffers();
    expect(document.querySelector('[data-row-id="1"]')!.classList).toContain("row-selected");

    expect(await rulesOf("row-selected")).toBe(
      ".row-selected { box-shadow: 0 0 0 2px #0A6CFF, 0 8px 22px -12px #0A6CFF66; " +
        '[data-theme="dark"] & { box-shadow: 0 0 0 2px #4C9BFF, 0 0 22px -6px #0A6CFF80; } }',
    );
  });

  it("shades the other rows, the offer's card and the scan bar by day only", async () => {
    await openOffers();
    const lifted = [
      document.querySelector('[data-row-id="2"]')!,
      screen.getByRole("article"),
      screen.getByRole("region", { name: fr["scan.label"] }),
    ];

    for (const element of lifted) expect(element.classList).toContain("lift");
    expect(await rulesOf("lift")).toBe(
      '.lift { box-shadow: 0 8px 26px -16px #1A56B066; [data-theme="dark"] & { box-shadow: none; } }',
    );
  });

  it("glows around Pour, Contre and the rings at night only", async () => {
    await openOffers();
    const card = within(screen.getByRole("article"));
    const block = (title: string) => card.getByText(title).closest("section")!;

    expect(block(fr["card.pros"]).classList).toContain("glow-plus");
    expect(block(fr["card.cons"]).classList).toContain("glow-minus");
    expect(screen.getByRole("article").querySelector("[data-score] svg")!.classList).toContain("score-ring");
    // Every rule of these three is under the night theme.
    for (const colour of ["plus", "minus"]) {
      expect(await rulesOf(`glow-${colour}`)).toBe(
        `[data-theme="dark"] .glow-${colour} { box-shadow: 0 0 26px -14px var(--ui-${colour}-border); }`,
      );
    }
    const ring = await rulesOf("score-ring");
    expect(ring).toMatch(/^\[data-theme="dark"\] \.score-ring \{/);
    expect(ring).toContain("filter: drop-shadow(0 0 5px color-mix(in srgb, currentColor 35%, transparent));");
  });
});
