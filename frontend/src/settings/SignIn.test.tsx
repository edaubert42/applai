import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Service } from "../api";
import { aScan, aService, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const PAGE = "https://www.jobteaser.com/fr/users/sign_in";
const signedOut = (overrides: Partial<Service> = {}) =>
  aService({ id: "alert_jobteaser", state: "orange", hint: "sign_in", connected: false, sign_in_url: PAGE, last_error_at: "2026-11-22T09:30:00Z", ...overrides });
const signedIn = aService({ id: "alert_jobteaser", connected: true });

const tick = () => act(() => new Promise<void>((resolve) => setTimeout(resolve)));

/** applAI's page, on Settings' sources in `language`, told these sites and errors. */
async function open(sites: Service[], { errors = [] as string[], language = "fr" as "fr" | "en" } = {}) {
  const told = { sites, errors, down: false, unfinished: false };
  localStorage.setItem("applai.language", language);
  fakeApi({
    ...reviewRoutes(),
    ...servicesRoutes(),
    "GET /api/services": () => (told.down ? new Response("err", { status: 500 }) : servicesRoutes({ sites: told.sites })["GET /api/services"]),
    "GET /api/scan": () => aScan({ last_scan: { ...aScan().last_scan!, errors: told.errors, ...(told.unfinished ? { finished_at: null } : {}) } }),
  });
  const words = language === "en" ? en : fr;
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: words["nav.settings"] }));
  fireEvent.click(screen.getByRole("button", { name: words["settings.section.sources"] }));
  await tick();
  const refresh = async () => {
    fireEvent.focus(window);
    await tick();
  };
  return { told, words, refresh };
}

const bell = () => screen.getByRole("button", { name: /^Notifications/ });
const cards = () => within(screen.getByRole("dialog")).queryAllByRole("listitem");
const row = (name: string) => within(within(screen.getByRole("main")).getByRole("heading", { level: 3, name }).closest("li") as HTMLElement);
const signIn = (inside: ReturnType<typeof within>, words: typeof fr | typeof en = fr) => inside.queryByRole("link", { name: words["services.sign_in"] });

describe("a site Chrome is signed out of", () => {
  it.each(["fr", "en"] as const)("says so on its notice and its row, each with Sign in, a new tab on its sign-in page, in %s", async (language) => {
    const { words } = await open([signedOut()], { language });
    fireEvent.click(bell());

    expect(cards()).toHaveLength(1);
    for (const inside of [within(cards()[0]!), row("JobTeaser")]) {
      expect(inside.getByText(words["settings.hint.sign_in"])).toBeTruthy();
      const link = signIn(inside, words)!;
      expect([link.getAttribute("href"), link.getAttribute("target"), link.getAttribute("rel")]).toEqual([PAGE, "_blank", "noopener noreferrer"]);
    }
    expect(row("JobTeaser").getByRole("img", { name: words["settings.state.orange"] })).toBeTruthy();
    expect([fr["services.sign_in"], en["services.sign_in"]]).toEqual(["Se connecter", "Sign in"]);
    expect([fr["settings.hint.sign_in"], en["settings.hint.sign_in"]]).toEqual(["Vous êtes déconnecté dans Chrome.", "You are signed out in Chrome."]);
  });

  it.each(["focus", "minute"])("loses both once signed in again, with no click in applAI: on the next %s", async (when) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { told, refresh } = await open([signedOut(), signedOut({ id: "glassdoor" })]);
    fireEvent.click(bell());
    expect(cards()).toHaveLength(2);

    told.sites = [signedIn];
    if (when === "focus") await refresh();
    else await act(() => vi.advanceTimersByTimeAsync(60_000));

    expect(cards()).toHaveLength(0);
    expect(signIn(row("JobTeaser"))).toBeNull();
    expect(row("JobTeaser").getByRole("img", { name: fr["settings.state.green"] })).toBeTruthy();
    expect(within(screen.getByRole("main")).queryByRole("heading", { name: "Glassdoor" })).toBeNull();
  });

  it("shows for a moment as it arrives, with Sign in, and goes once signed in again", async () => {
    const { told, refresh } = await open([signedIn]);
    const passing = () => within(document.querySelector<HTMLElement>("[data-passing]")!);
    expect(passing().queryByRole("listitem")).toBeNull();

    told.sites = [signedOut()];
    await refresh();
    expect(signIn(passing())!.getAttribute("href")).toBe(PAGE);

    told.sites = [signedIn];
    await refresh();
    expect(passing().queryByRole("listitem")).toBeNull();
  });

  it("keeps its row when applAI does not answer, says the state was not loaded, then forgets that", async () => {
    const { told, refresh } = await open([signedOut()]);
    told.down = true;
    await refresh();
    expect(signIn(row("JobTeaser"))).not.toBeNull();
    expect(screen.getByRole("alert").textContent).toBe(fr["settings.error"]);

    told.down = false;
    await refresh();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("has no Sign in for another problem of a site", async () => {
    await open([aService({ id: "alert_jobteaser", state: "red", hint: "open_site", last_error: "HTTP 500" })]);
    fireEvent.click(bell());
    expect(signIn(within(cards()[0]!))).toBeNull();
    expect(signIn(row("JobTeaser"))).toBeNull();
  });

  it("says once that Welcome to the Jungle's matches were not read signed out, and stays cleared either way", async () => {
    const { told, refresh } = await open([aService()], { errors: ["wttj_signed_out", "wttj_not_read"] });
    fireEvent.click(bell());
    const sentences = () => [...cards()[0]!.querySelectorAll("[data-sentence]")].map((sentence) => sentence.textContent);
    fireEvent.click(within(cards()[0]!).getByRole("button", { expanded: false }));
    expect(sentences()).toEqual([fr["message.wttj_signed_out"], fr["message.wttj_not_read"]]);

    told.sites = [signedOut({ id: "alert_wttj" })];
    await refresh();
    expect(sentences().sort()).toEqual([fr["message.wttj_not_read"], fr["settings.hint.sign_in"]].sort());

    fireEvent.click(screen.getByRole("button", { name: fr["notices.clear_all"] }));
    for (const sites of [[aService()], [signedOut({ id: "alert_wttj" })]]) {
      told.sites = sites;
      await refresh();
      expect(cards()).toHaveLength(0);
    }
  });

  it("comes back once signed out again after it was cleared, though a scan never finished", async () => {
    const { told, refresh } = await open([signedOut({ id: "glassdoor" })]);
    fireEvent.click(bell());
    fireEvent.click(screen.getByRole("button", { name: fr["notices.clear_all"] }));
    told.unfinished = true;
    await refresh();
    expect(cards()).toHaveLength(0);

    for (const sites of [[], [signedOut({ id: "glassdoor" })]]) {
      told.sites = sites;
      await refresh();
    }
    expect(cards()).toHaveLength(1);
  });
});
