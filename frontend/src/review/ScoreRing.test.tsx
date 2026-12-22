import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Card } from "../api";
import { aCard, fakeApi, reviewRoutes } from "../fake-api";
import fr from "../locales/fr.json";

afterEach(() => vi.unstubAllGlobals());

async function openOffers(...offers: Card[]) {
  fakeApi(reviewRoutes({ to_review: offers }));
  render(<App />);
  await screen.findByRole("article");
}

const rows = () => Array.from(document.querySelectorAll<HTMLElement>("[data-row-id]"));
const ringOf = (element: HTMLElement) => element.querySelector<HTMLElement>("[data-score]")!;
const words = (score: number) => fr["card.score"].replace("{n}", String(score));

describe("the score's ring", () => {
  it("is filled to the score, the number in its middle, and worded for screen readers", async () => {
    await openOffers(aCard({ score: 85 }));

    for (const holder of [rows()[0]!, screen.getByRole("article")]) {
      const ring = ringOf(holder);
      const filled = ring.querySelector<SVGCircleElement>("[data-score-fill]")!;
      expect(filled.style.strokeDasharray).toBe("85 100");
      expect(filled.getAttribute("pathLength")).toBe("100");
      const number = within(ring).getByText("85");
      expect(number.getAttribute("aria-hidden")).toBe("true");
      expect(number.classList).toContain("text-text");
      expect(within(ring).getByText(words(85))).toBeTruthy();
    }
  });

  it.each([
    [75, "text-score"],
    [74, "text-status-green"],
    [65, "text-status-green"],
    [64, "text-status-orange"],
    [55, "text-status-orange"],
    [54, "text-muted"],
  ])("colours a score of %i with %s, on a border track", async (score, tone) => {
    await openOffers(aCard({ score }));
    const svg = ringOf(rows()[0]!).querySelector("svg")!;

    expect(svg.classList).toContain(tone);
    expect(svg.querySelector("[data-score-fill]")?.getAttribute("stroke")).toBe("currentColor");
    expect(svg.querySelector("circle:not([data-score-fill])")?.classList).toContain("stroke-border");
  });

  it("is 72 px in the card's header, 52 px in a row and a compact header, its inside clear", async () => {
    await openOffers(aCard());
    const card = () => ringOf(screen.getByRole("article"));

    expect(card().classList).toContain("size-18");
    expect(ringOf(rows()[0]!).classList).toContain("size-13");
    expect(card().outerHTML).not.toMatch(/\bbg-/);
    for (const circle of card().querySelectorAll("circle")) expect(circle.getAttribute("fill")).toBe("none");
    fireEvent.keyDown(document, { key: "ArrowLeft" });
    expect(card().classList).toContain("size-13");
  });
});

describe("the offers' rows", () => {
  it("put the selected one on « selected », also when hovered", async () => {
    await openOffers(aCard(), aCard({ id: 2, title: "Développeuse web" }));
    const [first, second] = rows() as [HTMLElement, HTMLElement];

    expect(first.classList).toContain("bg-selected");
    expect(first.className).not.toMatch(/hover:bg-|\bbg-surface\b/);
    expect(second.classList).toContain("hover:bg-raised");
    fireEvent.click(second);
    expect(second.classList).toContain("bg-selected");
    expect(first.classList).not.toContain("bg-selected");
  });

  it("draw the stars in status-orange, the rating beside a row's star staying in unknown", async () => {
    const glassdoor = { rating: 4.3, url: "https://www.glassdoor.example.org/acme" };
    await openOffers(aCard({ glassdoor }));

    const link = screen.getByRole("link", { name: "Glassdoor 4,3" });
    for (const star of link.querySelectorAll("[data-star-fill] svg")) expect(star.classList).toContain("text-status-orange");
    const line = rows()[0]!.querySelector<HTMLElement>("[data-line]")!;
    expect(line.querySelector("svg")!.classList).toContain("text-status-orange");
    expect(within(line).getByText("4,3").parentElement!.classList).toContain("text-unknown");
  });
});
