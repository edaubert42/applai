import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aService, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const LAST = "2026-11-15T11:00:00Z";
const silent = aService({ id: "alert_hellowork", state: "orange", hint: "alert_silent", last_alert_at: LAST });
const outdated = aService({ id: "extension", state: "orange", hint: "reload_extension", connected: true });
const green = aService({ id: "alert_hellowork" });
const STOP = "POST /api/alerts/alert_hellowork/stop";

/** Réglages on `section`, with these routes. */
function open(language: "fr" | "en", routes: Parameters<typeof fakeApi>[0], section: "sources" | "applai" = "sources") {
  const calls = fakeApi({ ...reviewRoutes(), ...servicesRoutes(), ...routes });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.settings"] }));
  if (language === "en") fireEvent.click(screen.getByRole("button", { name: fr["language.en"] }));
  const words = language === "en" ? en : fr;
  const sidebar = within(screen.getByRole("navigation", { name: words["settings.sections"] }));
  fireEvent.click(sidebar.getByRole("button", { name: words[`settings.section.${section}`] }));
  return { calls, words };
}

const status = (sites = [silent, outdated]) => ({ sites, agents: [], mailbox: [], applai: [] });

async function row(name: string) {
  const heading = await screen.findByRole("heading", { level: 3, name });
  return within(heading.closest("li") as HTMLElement);
}

describe("a source whose alerts stopped", () => {
  it.each(["fr", "en"] as const)("shows the hint, the last alert's date and the button, which turns its row green, in %s", async (language) => {
    let shown = status([silent]);
    const { calls, words } = open(language, {
      "GET /api/services": () => shown,
      [STOP]: () => {
        shown = status([green]);
        return new Response(null, { status: 204 });
      },
    });
    const hellowork = await row("HelloWork");

    expect(hellowork.getByText(words["settings.hint.alert_silent"])).toBeTruthy();
    const [before, after] = words["services.alert.last"].split("{time}");
    expect(hellowork.getByText((text) => text.startsWith(before as string) && text.endsWith(after as string) && text.includes("15"))).toBeTruthy();
    expect(hellowork.getByRole("img", { name: words["settings.state.orange"] })).toBeTruthy();
    fireEvent.click(hellowork.getByRole("button", { name: words["services.alert.stop"] }));

    expect(await hellowork.findByRole("img", { name: words["settings.state.green"] })).toBeTruthy();
    expect(hellowork.queryByRole("button")).toBeNull();
    expect(calls.filter((call) => call.method !== "GET").map((call) => call.body)).toEqual([{ last_alert_at: LAST }]);
  });

  it("is counted and named by the header's chip, which shows its hint", async () => {
    open("fr", { "GET /api/services": status([silent]) });
    const header = within(screen.getByRole("banner"));

    const chip = await header.findByRole("button", { name: fr["services.orange"].replace("{names}", "HelloWork") });
    expect(chip.textContent).toBe(fr["services.chip.orange"].replace("{n}", "1"));
    fireEvent.click(chip);

    const list = within(screen.getByRole("list", { name: fr["services.errors"] }));
    expect(list.getByText(fr["settings.hint.alert_silent"])).toBeTruthy();
  });

  it("leaves another orange row without the button", async () => {
    open("fr", { "GET /api/services": status() }, "applai");
    const extension = await row(fr["settings.service.extension"]);

    expect(extension.getByRole("img", { name: fr["settings.state.orange"] })).toBeTruthy();
    expect(extension.queryByRole("button", { name: fr["services.alert.stop"] })).toBeNull();
  });

  it("stays orange and says so when the click fails, and a second try works", async () => {
    let shown = status([silent]);
    let asked = 0;
    open("fr", {
      "GET /api/services": () => shown,
      [STOP]: () => {
        if (asked++ === 0) return new Response("err", { status: 500 });
        shown = status([green]);
        return new Response(null, { status: 204 });
      },
    });
    const hellowork = await row("HelloWork");
    const stop = () => hellowork.getByRole("button", { name: fr["services.alert.stop"] }) as HTMLButtonElement;

    fireEvent.click(stop());

    expect((await hellowork.findByRole("alert")).textContent).toBe(fr["services.alert.failed"]);
    expect(hellowork.getByRole("img", { name: fr["settings.state.orange"] })).toBeTruthy();
    await vi.waitFor(() => expect(stop().disabled).toBe(false));
    fireEvent.click(stop());
    expect(await hellowork.findByRole("img", { name: fr["settings.state.green"] })).toBeTruthy();
  });

  it("does not say the click was not saved when only reading the services again fails", async () => {
    let saved = false;
    open("fr", {
      "GET /api/services": () => (saved ? new Response("err", { status: 500 }) : status([silent])),
      [STOP]: () => {
        saved = true;
        return new Response(null, { status: 204 });
      },
    });
    const hellowork = await row("HelloWork");
    const stop = hellowork.getByRole("button", { name: fr["services.alert.stop"] }) as HTMLButtonElement;

    fireEvent.click(stop);

    await vi.waitFor(() => expect(saved && !stop.disabled).toBe(true));
    expect(hellowork.queryByRole("alert")).toBeNull();
  });
});
