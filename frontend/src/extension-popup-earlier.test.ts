// The extension's window says how many times the candidate already applied at the offer's company.
import { afterEach, expect, test, vi } from "vitest";

import { openWindow, type Reply, settle, setup } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.unstubAllGlobals();
  document.documentElement.lang = "";
});

const PREVIEW = {
  title: "Chargée de logistique", company: "Northwind", cv_languages: ["fr", "en"], offer_language: "fr",
  application_id: null, refusal: null as unknown,
};
const earlier = (count: number) => ({ company: "Northwind", title: "Data engineer", status: "sent", count });

async function open(language: "fr" | "en", more: object) {
  const started: unknown[] = [];
  const route = (path: string, init?: RequestInit): Reply | undefined => {
    if (path === "/api/browser/copilot/preview") return { status: 200, body: { ...PREVIEW, ...more } };
    if (path !== "/api/browser/copilot") return undefined;
    started.push(JSON.parse(String(init?.body)));
    return { status: 500, body: {} };
  };
  const tab = setup({ lock: null, route });
  await tab.chrome.storage.local.set({ language });
  return { view: await openWindow(), started };
}
const line = (view: HTMLElement) => view.querySelector(".earlier")?.textContent;

test.each([
  ["fr", 1, "Tu as déjà postulé chez Northwind : « Data engineer ».", "Remplir avec applAI"],
  ["en", 1, "You already applied at Northwind: “Data engineer”.", "Fill with applAI"],
  ["fr", 3, "Tu as déjà postulé 3 fois chez Northwind, entre autres pour « Data engineer ».", "Remplir avec applAI"],
  ["en", 3, "You already applied 3 times at Northwind, for “Data engineer” among others.", "Fill with applAI"],
] as const)("in %s, %i earlier applications are said under the card, and the start still starts", async (language, count, said, start) => {
  const { view, started } = await open(language, { earlier_application: earlier(count) });

  expect(line(view)).toBe(said);
  expect(view.querySelector(".offer")?.nextElementSibling?.className).toBe("earlier");
  expect(view.querySelector(".earlier button, .earlier a")).toBeNull();
  [...view.querySelectorAll("button")].find((b) => b.textContent === start)?.click();
  for (let n = 0; n < 12; n++) await settle();
  expect(started).toHaveLength(1);
});

test("with no earlier application there is no line", async () => {
  const { view } = await open("en", { earlier_application: null });

  expect(view.textContent).toContain("Fill with applAI");
  expect(line(view)).toBeUndefined();
});

test.each([
  ["the same offer", { duplicate: { title: "Data engineer", company: "Northwind" } }],
  ["a full quota", { company: "Northwind", used: 1, max: 1, days: 90, next_free: null }],
  ["a dropped application", "refused_dropped_on:2026-03-03"],
])("a refusal for %s keeps its block alone", async (_, detail) => {
  const { view } = await open("en", { earlier_application: earlier(2), refusal: { status: 409, detail } });

  expect(view.querySelector(".refusal")).not.toBeNull();
  expect(line(view)).toBeUndefined();
});
