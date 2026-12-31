import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Services } from "../api";
import { aScan, aService, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

interface Told {
  services: Partial<Services>;
  errors: string[];
  running: boolean;
  cut: boolean;
  down: "" | "services" | "scan";
}

/** applAI as the test last told it. */
function applai(first: Partial<Told> = {}): Told {
  const told: Told = { services: {}, errors: [], running: false, cut: false, down: "", ...first };
  const boom = () => new Response("boom", { status: 500 });
  const last = () => ({ ...aScan().last_scan!, errors: told.errors, ...(told.cut || told.running ? { finished_at: null } : {}) });
  fakeApi({
    ...reviewRoutes(),
    "GET /api/scan": () => (told.down === "scan" ? boom() : aScan({ running: told.running, last_scan: last() })),
    "GET /api/services": () => (told.down === "services" ? boom() : servicesRoutes(told.services)["GET /api/services"]),
    "GET /api/writing-rules": [],
  });
  return told;
}

const tick = () => act(() => new Promise<void>((resolve) => setTimeout(resolve)));
/** The page asks again, as when the window regains focus. */
const refresh = async () => {
  fireEvent.focus(window);
  await tick();
};
const openPage = async () => {
  const page = render(<App />);
  await tick();
  return page;
};
const bell = () => screen.getByRole("button", { name: /^Notifications/ });
const toggle = () => fireEvent.click(bell());
const panel = () => screen.getByRole("dialog", { name: fr["notices.title"] });
const cards = () => [...panel().querySelectorAll<HTMLElement>("li[aria-label]")];
const names = () => cards().map((card) => card.getAttribute("aria-label"));
const card = (name: string) => within(panel()).getByRole("listitem", { name });
const sentences = (name: string) => [...card(name).querySelectorAll("[data-sentence]")].map((el) => el.textContent);
const clear = (name: string) => fireEvent.click(within(card(name)).getByRole("button", { name: fr["notices.clear"] }));
const clearAll = () => fireEvent.click(within(panel()).getByRole("button", { name: fr["notices.clear_all"] }));
const none = () => within(panel()).queryByText(fr["notices.none"]);

const MAILBOX = fr["settings.service.mailbox"];
const TRIAGE = fr["settings.service.triage"];
const OFFERS = fr["settings.service.scan"];
const mailbox = aService({ id: "mailbox", state: "red", hint: "mail_login" });
const triage = aService({ id: "triage", state: "orange", hint: "claude_login", last_error: "rate_limit" });
const both = { mailbox: [mailbox], agents: [triage] };
const triageSummary = (offers: string) => `Tri impossible pour ${offers} : limite d'usage atteinte. Nouvel essai au prochain scan.`;

describe("the notices behind the header's bell", () => {
  it("take the place of the services chip and of the red list under the search button", async () => {
    applai({ services: both, errors: ["linkedin_not_set"] });
    await openPage();

    expect(within(screen.getByRole("banner")).getByRole("button", { name: /^Notifications/ })).toBeTruthy();
    expect(screen.queryByText(/en panne|à vérifier/)).toBeNull();
    expect(screen.queryByText(fr["message.linkedin_not_set"])).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("open in a panel that a click outside, Escape or the bell closes, the focus back on the bell", async () => {
    applai({ services: both });
    await openPage();

    for (const close of [() => fireEvent.click(document.body), () => fireEvent.keyDown(document.body, { key: "Escape" }), toggle]) {
      toggle();
      fireEvent.click(panel());
      expect(bell().getAttribute("aria-expanded")).toBe("true");
      (document.activeElement as HTMLElement).blur();
      act(close);
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(document.activeElement).toBe(bell());
    }
  });

  it("show each on a card: logo and dot, name, time, sentence with no red, and Reload", async () => {
    const at = "2026-11-22T09:30:00Z";
    const extension = aService({ id: "extension", state: "red", hint: "reload_extension", connected: false, last_error: "send_captcha", last_error_at: at });
    const told = applai({ services: { sites: [extension] } });
    const post = vi.spyOn(window, "postMessage");
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await openPage();
    toggle();

    const shown = card(fr["settings.service.extension"]);
    expect(shown.querySelector("[data-logo='extension']")).not.toBeNull();
    expect(shown.querySelector(".bg-minus")).not.toBeNull();
    const time = new Date(at).toLocaleString("fr", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    expect(shown.textContent).toContain(time);
    expect(sentences(fr["settings.service.extension"])).toEqual([fr["message.send_captcha"]]);
    expect(shown.querySelector(".text-minus")).toBeNull();
    // Reload is at the card's right, beside the sentence and not under it.
    const column = shown.querySelector("[data-sentence]")!.parentElement!;
    expect(column.contains(within(shown).getByRole("button", { name: fr["services.reload"] }))).toBe(false);

    // A reload applAI then fails to check says so, and the card stays: the button can be clicked again.
    fireEvent.click(within(shown).getByRole("button", { name: fr["services.reload"] }));
    expect(post.mock.calls).toEqual([[{ type: "applai-reload" }, window.location.origin]]);
    told.down = "services";
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(within(card(fr["settings.service.extension"])).getByRole("alert").textContent).toBe(fr["settings.error"]);

    told.down = "";
    told.services = { sites: [{ ...extension, state: "green" }] };
    fireEvent.click(within(shown).getByRole("button", { name: fr["services.reload"] }));
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(names()).toEqual([]);
  });

  it("say what to do for a service with no error recorded, with Reload for the extension alone", async () => {
    const chrome = aService({ id: "claude_in_chrome", state: "red", hint: "reconnect_chrome" });
    const extension = aService({ id: "extension", state: "orange", hint: "set_extension_dir" });
    applai({ services: { sites: [extension], agents: [chrome, aService({ id: "triage" })] } });
    await openPage();
    toggle();

    expect(sentences("Claude in Chrome")).toEqual([fr["settings.hint.reconnect_chrome"]]);
    expect(sentences(fr["settings.service.extension"])).toEqual([fr["settings.hint.set_extension_dir"]]);
    expect(names()).toHaveLength(2);
    expect(within(panel()).queryByRole("button", { name: fr["services.reload"] })).toBeNull();
  });

  it("are the services red or orange and the scan's errors, once when both carry one, the newest first", async () => {
    const mail = ["A job alert was not read: a.", "A reply was not read, the next scan tries again: b."];
    const errors = [...mail, "linkedin_rate_limited", triageSummary("2 offres")];
    applai({
      errors,
      services: {
        sites: [aService({ id: "alert_linkedin", state: "red", last_error: "linkedin_rate_limited", last_error_at: "2026-11-22T09:00:00Z" }), aService()],
        mailbox: [{ ...mailbox, last_error: mail.join("; "), last_error_at: "2026-11-22T05:00:00Z" }],
        agents: [{ ...triage, last_error_at: "2026-11-22T04:00:00Z" }],
        applai: [aService({ id: "scan", state: "red", last_error: errors.join("; "), last_error_at: "2026-11-22T06:02:00Z" })],
      },
    });
    await openPage();
    toggle();

    expect(names()).toEqual(["LinkedIn", MAILBOX, TRIAGE]);
    expect(sentences("LinkedIn")).toEqual([fr["message.linkedin_rate_limited"]]);
    expect(within(card(MAILBOX)).getByRole("button", { expanded: false }).textContent).toContain("2");
    expect(sentences(TRIAGE)).toEqual([triageSummary("2 offres")]);
    expect(cards().every((each) => each.querySelector("[data-new]"))).toBe(true);
  });

  it("give one service one card, its errors stacked and each shown by a click; those naming only an offer share one", async () => {
    const offers = ["Offer 12: its page was not read: HTTP 500.", "offer 13: HTTP 500"];
    applai({ errors: ["linkedin_not_set", "linkedin_offer:562:linkedin_stopped", ...offers] });
    await openPage();
    toggle();

    expect(names()).toEqual(["LinkedIn", OFFERS]);
    expect(sentences("LinkedIn")).toEqual([fr["message.linkedin_not_set"]]);
    const stack = within(card(OFFERS)).getByRole("button", { expanded: false });
    expect(stack.textContent).toBe(`${offers[0]}2`);
    fireEvent.click(stack);
    expect(sentences(OFFERS)).toEqual(offers);
  });

  it("show a failed offer page once, on the card of the one site that carries it", async () => {
    const error = "Offer 12: its page was not read: HTTP 500.";
    const site = (id: string) => aService({ id, state: "red", last_error: "HTTP 500" });
    const told = applai({ errors: [error], services: { sites: [site("extension"), site("alert_wttj")] } });
    await openPage();
    toggle();

    expect(cards()).toHaveLength(1);
    expect(sentences(names()[0]!)).toEqual([error]);
    expect(names()).not.toContain(OFFERS);
    expect(names()).not.toContain(fr["settings.service.extension"]);

    // Two sites with the same cause: which one the offer is of is not known, and neither is hidden.
    told.services = { sites: [site("alert_wttj"), site("alert_linkedin")] };
    await refresh();
    expect(names()).toContain(OFFERS);
    expect(names()).toContain("LinkedIn");
    expect(cards()).toHaveLength(3);
  });

  it.each(["reload_extension", "set_extension_dir"])("keep the extension's card for %s beside the site's that carries the same failed page", async (hint) => {
    const EXTENSION = fr["settings.service.extension"];
    const error = "Offer 12: its page was not read: HTTP 500.";
    const site = (id: string, todo = "open_site") => aService({ id, state: "red", last_error: "HTTP 500", hint: todo });
    const jobteaser = site("alert_jobteaser");
    const told = applai({ errors: [error], services: { sites: [site("extension"), jobteaser] } });
    await openPage();
    toggle();
    expect(names()).not.toContain(EXTENSION);
    clearAll();

    // What to do about the extension is a problem of its own, new though the page's was cleared.
    told.services = { sites: [site("extension", hint), jobteaser] };
    await refresh();
    expect(names()).toEqual([EXTENSION]);
    expect(sentences(EXTENSION)).toEqual([fr[`settings.hint.${hint}` as keyof typeof fr]]);
    expect(within(card(EXTENSION)).queryAllByRole("button", { name: fr["services.reload"] })).toHaveLength(hint === "reload_extension" ? 1 : 0);

    // Cleared, it stays so when the next scan no longer meets the page's error.
    clearAll();
    told.errors = [];
    await refresh();
    expect(names()).not.toContain(EXTENSION);
  });

  it("bring the extension back when it must be reloaded, though its own failed page was cleared", async () => {
    const EXTENSION = fr["settings.service.extension"];
    const extension = aService({ id: "extension", state: "red", last_error: "HTTP 500", hint: "open_site" });
    const told = applai({ errors: ["Offer 12: HTTP 500"], services: { sites: [extension] } });
    await openPage();
    toggle();
    expect(sentences(EXTENSION)).toEqual(["Offer 12: HTTP 500"]);
    clearAll();

    told.services = { sites: [{ ...extension, hint: "reload_extension" }] };
    await refresh();
    expect(sentences(EXTENSION)).toEqual([fr["settings.hint.reload_extension"]]);
    expect(within(card(EXTENSION)).getByRole("button", { name: fr["services.reload"] })).toBeTruthy();
  });

  it.each([true, false])("keep a page's error cleared while the extension must be reloaded, then not (a site's too: %s)", async (shared) => {
    const EXTENSION = fr["settings.service.extension"];
    const extension = aService({ id: "extension", state: "red", last_error: "HTTP 500", hint: "open_site" });
    const others = shared ? [{ ...extension, id: "alert_jobteaser" }] : [];
    const told = applai({ errors: shared ? ["Offer 12: HTTP 500"] : [], services: { sites: [extension, ...others] } });
    await openPage();
    toggle();
    clearAll();

    for (let times = 0; times < 2; times++) {
      told.services = { sites: [{ ...extension, hint: "reload_extension" }, ...others] };
      await refresh();
      expect(names()).toEqual([EXTENSION]); // disconnected again: that problem is new each time
      told.services = { sites: [extension, ...others] };
      await refresh();
      expect(names()).toEqual([]);
    }

    told.services = { sites: [{ ...extension, state: "green", last_error: null, hint: null }] };
    told.errors = [];
    await refresh();
    told.services = { sites: [extension] };
    await refresh();
    expect(names()).toEqual([EXTENSION]); // it ended, then came back
  });

  it.each([true, false])("keep a page's error cleared on the card that asked for a reload, until it ends, even during a scan (met again: %s)", async (again) => {
    const EXTENSION = fr["settings.service.extension"];
    const open = aService({ id: "extension", state: "red", last_error: "HTTP 500", hint: "open_site" });
    const told = applai({ services: { sites: [{ ...open, hint: "reload_extension" }] } });
    await openPage();
    toggle();
    expect(sentences(EXTENSION)).toEqual(["HTTP 500"]);
    clearAll();

    if (again) {
      told.services = { sites: [open] };
      await refresh();
      expect(names()).toEqual([]);
    }

    Object.assign(told, { running: true, services: { sites: [{ ...open, state: "green", last_error: null, hint: null }] } });
    await refresh();
    told.services = { sites: [open] };
    await refresh();
    expect(names()).toEqual([EXTENSION]);
  });

  it("keep the extension's reload cleared when only the page's error told on the site's card changes", async () => {
    const EXTENSION = fr["settings.service.extension"];
    const tell = (cause: string | null) => {
      const site = (id: string, hint: string) => aService({ id, state: "red", last_error: cause, hint });
      return {
        errors: cause ? [`Offer 12: ${cause}`] : [],
        services: { sites: [site("extension", "reload_extension"), ...(cause ? [site("alert_jobteaser", "open_site")] : [])] },
      };
    };
    const told = applai(tell("HTTP 500"));
    await openPage();
    toggle();
    expect(sentences(EXTENSION)).toEqual([fr["settings.hint.reload_extension"]]);
    clearAll();

    for (const cause of ["timeout", null, "HTTP 404"]) {
      Object.assign(told, tell(cause));
      await refresh();
      expect(names()).not.toContain(EXTENSION);
    }
  });

  it("bring Triage back with a new cause, though the last scan's summary was cleared", async () => {
    const told = applai({ services: { agents: [triage] }, errors: [triageSummary("2 offres")] });
    await openPage();
    toggle();
    clearAll();

    told.services = { agents: [{ ...triage, last_error: "timeout" }] };
    await refresh();
    expect(names()).toEqual([TRIAGE]);
    expect(sentences(TRIAGE)).toEqual([fr["message.timeout"]]);
  });

  it.each(["running", "cut"] as const)("bring back a service that recovered and failed again while the scan is %s", async (scan) => {
    const told = applai({ services: both, errors: [triageSummary("2 offres")] });
    await openPage();
    toggle();
    clearAll();

    Object.assign(told, { [scan]: true, errors: [], services: { mailbox: [{ ...mailbox, state: "green" }], agents: [{ ...triage, state: "green" }] } });
    await refresh();
    told.services = both;
    await refresh();
    expect(names().sort()).toEqual([MAILBOX, TRIAGE]);
  });

  it("are counted by the bell until the panel opens, which dots those not seen yet", async () => {
    const told = applai({ services: { mailbox: [mailbox] } });
    await openPage();

    expect(bell().getAttribute("aria-label")).toBe(`${fr["notices.title"]} (1)`);
    expect(bell().textContent).toBe("1");
    toggle();
    expect(bell().textContent).toBe("");
    expect(bell().getAttribute("aria-label")).toBe(fr["notices.title"]);
    expect(card(MAILBOX).querySelector("[data-new]")).not.toBeNull();
    toggle();
    toggle();
    expect(card(MAILBOX).querySelector("[data-new]")).toBeNull();
    toggle();

    told.services = both;
    await refresh();
    expect(bell().textContent).toBe("1");
  });

  it("go on Clear and Clear all, and come back only once their problem ended and came back, or its cause changed", async () => {
    const told = applai({ services: both });
    await openPage();
    toggle();

    clear(MAILBOX);
    expect(names()).toEqual([TRIAGE]);
    clearAll();
    await refresh();
    expect(names()).toEqual([]);
    expect(none()).not.toBeNull();

    told.services = { agents: [triage] };
    await refresh();
    told.services = both;
    await refresh();
    expect(names()).toEqual([MAILBOX]);

    told.services = { mailbox: [mailbox], agents: [{ ...triage, last_error: "timeout" }] };
    await refresh();
    expect(names()).toContain(TRIAGE);
  });

  it("do not take for new the same problem met by the next scan, a LinkedIn refusal at another hour included", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const first = ["linkedin_search_refused:429:14:20", triageSummary("3 offres"), "Offer 12: HTTP 500"];
    const told = applai({ services: { agents: [triage] }, errors: first });
    await openPage();
    toggle();
    clearAll();

    Object.assign(told, { running: true, errors: [] }); // the next scan starts
    await refresh();
    expect(names()).toEqual([]);
    told.running = false; // and ends before the LinkedIn search is read again
    await refresh();
    told.errors = ["linkedin_search_refused:429:15:40", "linkedin_search_refused:429:16:40", triageSummary("1 offre")];
    await refresh();
    expect(names()).toEqual([]);

    told.errors = ["linkedin_search_refused:403:17:40"];
    await refresh();
    expect(names()).toEqual([fr["settings.service.search_linkedin"]]);
    clearAll();

    told.errors = [];
    await refresh();
    vi.setSystemTime(Date.now() + 25 * 3_600_000); // a day with no refusal: that problem ended
    await refresh();
    told.errors = ["linkedin_search_refused:403:17:40"];
    await refresh();
    expect(names()).toEqual([fr["settings.service.search_linkedin"]]);
  });

  it("do not forget a problem over a scan cut off before it met it again", async () => {
    const told = applai({ errors: ["Offer 12: HTTP 500"] });
    await openPage();
    toggle();
    clearAll();

    Object.assign(told, { cut: true, errors: [] }); // applAI restarted during the next scan
    await refresh();
    Object.assign(told, { cut: false, errors: ["Offer 12: HTTP 500"] });
    await refresh();
    expect(names()).toEqual([]);
  });

  it("stay seen and cleared when the page is reloaded", async () => {
    applai({ services: both });
    await openPage();
    toggle();
    clear(MAILBOX);
    cleanup();

    await openPage();
    expect(bell().textContent).toBe("");
    toggle();
    expect(names()).toEqual([TRIAGE]);
    expect(card(TRIAGE).querySelector("[data-new]")).toBeNull();
  });

  it("keep what two open pages each cleared", async () => {
    applai({ services: both });
    const pages = [await openPage(), await openPage()];
    for (const [i, name] of [MAILBOX, TRIAGE].entries()) {
      const page = within(pages[i]!.container);
      fireEvent.click(page.getByRole("button", { name: /^Notifications/ }));
      const shown = within(page.getByRole("listitem", { name }));
      fireEvent.click(shown.getByRole("button", { name: fr["notices.clear"] }));
    }
    cleanup();

    await openPage();
    toggle();
    expect(names()).toEqual([]);
  });

  it.each(["services", "scan"] as const)("stay as they were when GET /api/%s does not answer, and never say there is none", async (down) => {
    const told = applai({ services: both, down });
    await openPage();
    toggle();
    expect(none()).toBeNull();

    told.down = "";
    await refresh();
    toggle();
    Object.assign(told, { down, services: {} });
    await refresh();
    toggle();
    expect(names()).toEqual([TRIAGE, MAILBOX]);
    clearAll();
    expect(none()).toBeNull();

    Object.assign(told, { down: "", services: both });
    await refresh();
    expect(names()).toEqual([]); // still cleared: the failure ended no problem
  });

  it("say when there is none, and lead to Settings, which shows every service, cleared or not", async () => {
    const told = applai();
    await openPage();
    toggle();
    expect(none()).not.toBeNull();

    told.services = { mailbox: [mailbox] };
    await refresh();
    clear(MAILBOX);
    fireEvent.click(within(panel()).getByRole("link", { name: fr["nav.settings"] }));
    await tick();

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(fr["nav.settings"]);
    fireEvent.click(screen.getByRole("button", { name: fr["settings.section.sources"] }));
    expect(screen.getByRole("heading", { name: MAILBOX })).toBeTruthy();
  });
});
