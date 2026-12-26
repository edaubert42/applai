import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aScan, aService, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";
import { serverMessage, serverMessages } from "../shared/lib/server-message";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const fill = (template: string, values: Record<string, string>) =>
  template.replace(/\{(\w+)\}/g, (_, name: string) => values[name] ?? "");

const scanBar = () => within(screen.getByRole("region", { name: fr["scan.label"] }));
const header = () => within(screen.getByRole("banner"));
/** Every state of the chip says "voir les Réglages" in its label; the navigation buttons do not. */
const CHIP = /voir les Réglages/;

const red = aService({ id: "mailbox", state: "red", hint: "Run applai mail login." });
const orange = aService({ id: "triage", state: "orange", hint: "Check Claude login, API key, or quota." });

function openReview(services: Parameters<typeof servicesRoutes>[0]) {
  fakeApi({ ...reviewRoutes(), ...servicesRoutes(services) });
  render(<App />);
}

describe("the header's services chip", () => {
  it("is red with one red service and one orange, counts and names the red one and opens its error", async () => {
    openReview({ sites: [aService()], agents: [orange], mailbox: [red] });

    const name = fill(fr["services.red"], { names: fr["settings.service.mailbox"] });
    const chip = await header().findByRole("button", { name });
    expect(chip.textContent).toBe(fill(fr["services.chip.red"], { n: "1" }));
    expect(chip.getAttribute("title")).toBe(name);
    expect(chip.getAttribute("aria-expanded")).toBe("false");
    expect(chip.querySelector(".bg-minus")).not.toBeNull();
    expect(scanBar().queryByRole("button", { name })).toBeNull();
    expect(scanBar().queryByText(/en panne/i)).toBeNull();
  });

  it("opens the recent errors on a click: each with its time, its service and its French message", async () => {
    const at = "2026-11-22T09:30:00Z";
    openReview({
      sites: [aService({ id: "alert_wttj", state: "orange", last_error: "send_captcha", last_error_at: at })],
      agents: [orange, aService({ id: "triage", state: "green" })],
    });

    const chip = await header().findByRole("button", { name: CHIP });
    expect(screen.queryByRole("list", { name: fr["services.errors"] })).toBeNull();
    fireEvent.click(chip);

    expect(chip.getAttribute("aria-expanded")).toBe("true");
    const items = within(screen.getByRole("list", { name: fr["services.errors"] }))
      .getAllByRole("listitem")
      .map((item) => item.textContent);
    const time = new Date(at).toLocaleString("fr", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    expect(items).toHaveLength(2);
    expect(items[0]).toContain(time);
    expect(items[0]).toContain(fr["settings.service.alert_wttj"]);
    expect(items[0]).toContain(fr["message.send_captcha"]);
    expect(items[1]).toContain(fr["settings.service.triage"]);
    expect(items[1]).toContain("Check Claude login, API key, or quota."); // no error recorded: its hint
  });

  it("names Claude in Chrome when it is broken and tells in French to reopen Chrome and reconnect it", async () => {
    const chrome = aService({ id: "claude_in_chrome", state: "red", hint: "reconnect_chrome" });
    openReview({ agents: [chrome] });

    const name = fill(fr["services.red"], { names: "Claude in Chrome" });
    fireEvent.click(await header().findByRole("button", { name }));

    const [item] = within(screen.getByRole("list", { name: fr["services.errors"] })).getAllByRole("listitem");
    expect(item?.textContent).toContain("Claude in Chrome");
    expect(item?.textContent).toContain("Ouvrez Chrome et reconnectez Claude in Chrome");
  });

  it("leads to Réglages from the open list, and closes it on a second click", async () => {
    openReview({ mailbox: [red] });

    const chip = await header().findByRole("button", { name: CHIP });
    fireEvent.click(chip);
    fireEvent.click(screen.getByRole("link", { name: fr["nav.settings"] }));

    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(fr["nav.settings"]);
    expect(screen.getByRole("button", { name: fr["nav.settings"] }).getAttribute("aria-current")).toBe("page");
    const sidebar = within(screen.getByRole("navigation", { name: fr["settings.sections"] }));
    expect(sidebar.getByRole("button", { name: fr["settings.section.general"] }).getAttribute("aria-current")).toBe("true");
    expect(screen.queryByRole("list", { name: fr["services.errors"] })).toBeNull();

    fireEvent.click(chip);
    expect(screen.getByRole("list", { name: fr["services.errors"] })).toBeTruthy();
    fireEvent.click(chip);
    expect(screen.queryByRole("list", { name: fr["services.errors"] })).toBeNull();
  });

  it("shows Relancer under the extension in the open list, not under another service, and turns green once it answers", async () => {
    const post = vi.spyOn(window, "postMessage");
    let extension = aService({ id: "extension", state: "red", hint: "reload_extension", connected: false });
    const mailbox = aService({ id: "mailbox", state: "red", hint: "mail_login" });
    const calls = fakeApi({ ...reviewRoutes(), "GET /api/services": () => ({ ...servicesRoutes()["GET /api/services"], sites: [extension], mailbox: [mailbox] }) });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<App />);

    fireEvent.click(await header().findByRole("button", { name: CHIP }));
    const [extensionItem, mailboxItem] = within(screen.getByRole("list", { name: fr["services.errors"] }))
      .getAllByRole("listitem") as [HTMLElement, HTMLElement];
    expect(within(mailboxItem).queryByRole("button", { name: fr["services.reload"] })).toBeNull();
    fireEvent.click(within(extensionItem).getByRole("button", { name: fr["services.reload"] }));
    expect(post.mock.calls).toEqual([[{ type: "applai-reload" }, window.location.origin]]);

    extension = aService({ id: "extension", state: "green", connected: true });
    await act(() => vi.advanceTimersByTimeAsync(10_000));

    const items = within(screen.getByRole("list", { name: fr["services.errors"] })).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([expect.stringContaining(fr["settings.service.mailbox"])]);
    expect(calls.filter((call) => call.method !== "GET")).toEqual([]);
  });

  it("says in the open list to set APPLAI_EXTENSION_DIR for an outdated extension, with no Relancer button", async () => {
    const extension = aService({ id: "extension", state: "orange", hint: "set_extension_dir", connected: true });
    fakeApi({ ...reviewRoutes(), "GET /api/services": () => ({ ...servicesRoutes()["GET /api/services"], sites: [extension] }) });
    render(<App />);

    fireEvent.click(await header().findByRole("button", { name: CHIP }));

    const item = within(screen.getByRole("list", { name: fr["services.errors"] })).getByRole("listitem");
    expect(within(item).getByText(fr["settings.hint.set_extension_dir"])).toBeTruthy();
    expect(within(item).queryByRole("button", { name: fr["services.reload"] })).toBeNull();
  });

  it("closes the open list on a click outside it, not on a click inside", async () => {
    openReview({ mailbox: [red] });

    const chip = await header().findByRole("button", { name: CHIP });
    fireEvent.click(chip);
    const list = screen.getByRole("list", { name: fr["services.errors"] });
    fireEvent.pointerDown(list);
    expect(screen.getByRole("list", { name: fr["services.errors"] })).toBeTruthy();

    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("list", { name: fr["services.errors"] })).toBeNull();
    expect(chip.getAttribute("aria-expanded")).toBe("false");
  });

  it("counts and names every red service", async () => {
    const extension = aService({ id: "extension", state: "red", hint: "Install the extension." });
    openReview({ sites: [extension], mailbox: [red] });

    const names = `${fr["settings.service.extension"]}, ${fr["settings.service.mailbox"]}`;
    const chip = await header().findByRole("button", { name: fill(fr["services.red"], { names }) });
    expect(chip.textContent).toBe(fill(fr["services.chip.red"], { n: "2" }));
  });

  it("is orange with only an orange service, counts it in the singular", async () => {
    openReview({ sites: [aService()], agents: [orange] });

    const name = fill(fr["services.orange"], { names: fr["settings.service.triage"] });
    const chip = await header().findByRole("button", { name });
    expect(chip.textContent).toBe(fill(fr["services.chip.orange.one"], { n: "1" }));
    expect(chip.querySelector(".bg-unknown")).not.toBeNull();
  });

  it("counts several orange services in the plural", async () => {
    openReview({ sites: [aService({ state: "orange" })], agents: [orange] });

    const chip = await header().findByRole("button", { name: CHIP });
    expect(chip.textContent).toBe(fill(fr["services.chip.orange.other"], { n: "2" }));
  });

  it("is a green dot alone, not a button, when no service is red or orange", async () => {
    openReview({ sites: [aService()], agents: [aService({ id: "triage" })] });

    const dot = await header().findByRole("img", { name: fr["services.green"] });
    expect(dot.className).toContain("bg-plus");
    expect(dot.textContent).toBe("");
    expect(header().queryByRole("button", { name: CHIP })).toBeNull();
  });

  it("shows no count when every service is green, whatever error it once had", async () => {
    const over = aService({ id: "triage", state: "green", last_error: "exit", last_error_at: "2026-11-20T09:00:00Z" });
    openReview({ sites: [aService()], agents: [over] });

    await header().findByRole("img", { name: fr["services.green"] });
    expect(header().queryByRole("button", { name: CHIP })).toBeNull();
    expect(header().queryByText(/\d/)).toBeNull();
  });

  it("shows no dot when the services' state is unknown", async () => {
    fakeApi({ ...reviewRoutes(), "GET /api/services": new Response("boom", { status: 500 }) });
    render(<App />);

    await scanBar().findByText(/Dernière recherche/);
    expect(header().queryByRole("img", { name: fr["services.green"] })).toBeNull();
    expect(header().queryByRole("button", { name: CHIP })).toBeNull();
  });
});

describe("the scan bar", () => {
  it("shows the last and the next scan on the action row, and no LinkedIn reads of the day", async () => {
    fakeApi({ ...reviewRoutes(), ...servicesRoutes() });
    render(<App />);

    const last = await scanBar().findByText(/^Dernière recherche /);
    expect(last.textContent).toMatch(/^Dernière recherche .+ · prochaine .+$/);
    expect(scanBar().queryByText(/Lectures LinkedIn/)).toBeNull();
    expect(scanBar().queryByText(/Nouvelles offres/)).toBeNull();
  });

  it("shows how many of the new LinkedIn offers a running scan went through", async () => {
    const scan = aScan({ running: true, linkedin_progress: { read: 12, total: 130 } });
    fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes() });
    render(<App />);

    expect(await scanBar().findByText("LinkedIn 12 / 130")).toBeTruthy();
  });

  it("shows no LinkedIn progress when no scan reads LinkedIn", async () => {
    fakeApi({ ...reviewRoutes(), ...servicesRoutes() });
    render(<App />);

    await scanBar().findByText(/^Dernière recherche /);
    expect(scanBar().queryByText(/LinkedIn \d+ \/ \d+/)).toBeNull();
  });
});

describe("the offers of the last 24 hours", () => {
  it("are counted, by service with its logo, and by hand as Ajoutée", async () => {
    const scan = aScan({ last_24h: { alert_linkedin: 12, manual: 1 } });
    fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes() });
    render(<App />);

    expect(await scanBar().findByText(fill(fr["scan.last_24h.other"], { n: "13" }))).toBeTruthy();
    const linkedin = scanBar().getByText("LinkedIn 12").closest("li");
    expect(linkedin?.querySelector("[data-logo='alert_linkedin']")).not.toBeNull();
    const byHand = scanBar().getByText(`${fr["scan.manual"]} 1`).closest("li");
    expect(byHand?.querySelector("[data-logo='manual']")).not.toBeNull();
    expect(scanBar().queryByText(/Lectures LinkedIn aujourd’hui/)).toBeNull();
  });

  it("show only the sources that have offers", async () => {
    const scan = aScan({ last_24h: { alert_linkedin: 1, alert_wttj: 0 } });
    fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes() });
    render(<App />);

    expect(await scanBar().findByText(fill(fr["scan.last_24h.one"], { n: "1" }))).toBeTruthy();
    expect(scanBar().getByText("LinkedIn 1")).toBeTruthy();
    expect(scanBar().queryByText(/Welcome to the Jungle/)).toBeNull();
  });

  it("name the LinkedIn search apart from the LinkedIn alerts", async () => {
    const scan = aScan({ last_24h: { alert_linkedin: 2, search_linkedin: 3 } });
    fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes() });
    render(<App />);

    const search = (await scanBar().findByText("Recherche LinkedIn 3")).closest("li");
    expect(search?.querySelector("img[data-logo='search_linkedin']")).not.toBeNull();
    expect(scanBar().getByText("LinkedIn 2")).toBeTruthy();
  });
});

describe.each([
  ["fr", fr, ["LinkedIn a répondu HTTP 429 à 14:20", "pas pu être chargée à 14:20", "à 14:20, LinkedIn a montré une page de connexion"], "attend au moins une heure", "Scindez-la en deux"],
  ["en", en, ["LinkedIn answered HTTP 429 at 14:20", "could not be loaded at 14:20", "at 14:20, LinkedIn showed a sign-in page"], "waits at least an hour", "Split it into two"],
] as const)("a LinkedIn search's errors, in %s", (_, words, failures, wait, split) => {
  const lookup = (key: string) => (words as Record<string, string>)[key];

  it("say when it failed and that the next search waits an hour", () => {
    const codes = ["linkedin_search_refused:429:14:20", "linkedin_search_not_loaded:14:20", "linkedin_search_no_list:14:20"];
    codes.forEach((code, i) => {
      const said = serverMessage(code, lookup);
      expect(said).toContain(failures[i]);
      expect(said).toContain(wait);
      expect(serverMessages(`${code}; linkedin_not_set`, lookup)).toContain(said); // as Settings joins them
    });
  });

  it("name the search to split when its page is full", () => {
    const said = serverMessage('linkedin_search_full:"AI Engineer" OR "AI Developer"', lookup);
    expect(said).toContain('"AI Engineer" OR "AI Developer"');
    expect(said).toContain(split);
    expect(said).not.toContain(wait);
  });
});

describe.each([
  ["fr", fr, "votre compte a donc fait la recherche à la place", "aucune offre n’a été lue", {
    linkedin_not_set: "APPLAI_LINKEDIN_MCP",
    linkedin_bad_command: "n’est pas une ligne de commande",
    linkedin_not_started: "n’a pas pu démarrer",
    linkedin_timeout: "n’a pas répondu à temps",
    linkedin_stopped: "s’est arrêté",
    "linkedin_failed:ValueError": "a échoué (ValueError)",
    linkedin_not_json: "n’a pas répondu en JSON",
    linkedin_not_read: "n’a pas pu faire la recherche",
    linkedin_search_unreadable: "liste d’offres qu’applAI sait lire",
    "linkedin_search_titles:24:25": "applAI a lu 24 titres pour 25 offres",
    "linkedin_search_limit:10": "a fait 10 recherches, autant qu’applAI en permet par jour. Le décompte repart de zéro à minuit UTC",
    linkedin_limit: "autant de lectures et de recherches LinkedIn qu’applAI en permet par jour. Le décompte repart de zéro à minuit UTC",
  }],
  ["en", en, "your account ran the search instead", "no offer was read", {
    linkedin_not_set: "APPLAI_LINKEDIN_MCP",
    linkedin_bad_command: "is not a command line",
    linkedin_not_started: "could not be started",
    linkedin_timeout: "did not answer in time",
    linkedin_stopped: "server stopped",
    "linkedin_failed:ValueError": "failed (ValueError)",
    linkedin_not_json: "did not answer in JSON",
    linkedin_not_read: "could not run the search",
    linkedin_search_unreadable: "a list of offers applAI can read",
    "linkedin_search_titles:24:25": "applAI read 24 titles for 25 offers",
    "linkedin_search_limit:10": "ran 10 searches, as many as applAI allows in a day. The count starts again at midnight UTC",
    linkedin_limit: "as many LinkedIn reads and searches as applAI allows in a day. The count starts again at midnight UTC",
  }],
] as const)("a LinkedIn search run with the candidate's account, in %s", (_, words, instead, none, reasons) => {
  const lookup = (key: string) => (words as Record<string, string>)[key];

  it("is told with the refusal that led to it, which no longer says that no offer was read", () => {
    for (const code of ["linkedin_search_refused_account:429:14:20", "linkedin_search_no_list_account:14:20"]) {
      const said = serverMessage(code, lookup);
      expect(said).toContain("14:20");
      expect(said).toContain(instead);
      expect(said).not.toContain(none);
    }
  });

  it.each(Object.entries(reasons))("says why it gave no offers: %s", (code, reason) => {
    const said = serverMessage(`linkedin_search_account:${code}`, lookup);
    expect(said).toContain(reason);
    expect(said).toMatch(/^(Recherche LinkedIn avec votre compte|LinkedIn search with your account)/);
    expect(said).not.toMatch(/linkedin_|\{|lire l’offre|read the offer\b/);
    expect(serverMessages(`linkedin_not_set; linkedin_search_account:${code}`, lookup)).toContain(said);
  });
});

describe("LinkedIn errors, in French", () => {
  const ENGLISH = /MCP server stopped|calls failed|could not read|no text|daily limit|did not answer|not started|failed \(/i;
  const errors = [
    "linkedin_offer:562:linkedin_stopped",
    "linkedin_offer:563:linkedin_failed:ValueError",
    "linkedin_offer:564:linkedin_no_text:description_missing",
    "linkedin_scan_stopped:3",
    "linkedin_not_set",
    "linkedin_reads_stopped:TimeoutError",  ];

  it("words each LinkedIn error of the last scan in the scan bar", async () => {
    const scan = aScan({ last_scan: { ...aScan().last_scan!, errors } });
    fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes() });
    render(<App />);

    const items = (await scanBar().findAllByRole("listitem")).map((item) => item.textContent);
    expect(items).toEqual([
      "LinkedIn, offre 562 : Le service LinkedIn MCP s’est arrêté.",
      "LinkedIn, offre 563 : Le service LinkedIn MCP a échoué (ValueError).",
      "LinkedIn, offre 564 : LinkedIn n’a donné aucun texte pour l’offre.",
      fill(fr["message.linkedin_scan_stopped"], { detail: "3" }),
      fr["message.linkedin_not_set"],
      "LinkedIn : les lectures se sont arrêtées (TimeoutError).",
    ]);
    expect(items.some((item) => ENGLISH.test(item ?? ""))).toBe(false);
  });

  it.each(["linkedin_rate_limited", "linkedin_account_restricted", "linkedin_auth_required"] as const)(
    "words the stop %s in the scan bar and in the recent errors, with where to resume",
    async (code) => {
      const scan = aScan({ last_scan: { ...aScan().last_scan!, errors: [code] } });
      const linkedin = aService({ id: "alert_linkedin", state: "red", hint: code, last_error: code, stop_id: 1 });
      fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes({ sites: [linkedin] }) });
      render(<App />);

      const sentence = fr[`message.${code}`];
      expect(sentence).toContain("« Reprendre » (Réglages, Sources, LinkedIn)");
      expect(await scanBar().findByText(sentence)).toBeTruthy();
      fireEvent.click(await header().findByRole("button", { name: CHIP }));
      expect(within(screen.getByRole("list", { name: fr["services.errors"] })).getByText(sentence)).toBeTruthy();
    },
  );

  it("words the LinkedIn errors the scan service joins in the recent errors", async () => {
    const scan = aService({ id: "scan", state: "red", last_error: errors.slice(0, 4).join("; "), last_error_at: "2026-11-22T09:30:00Z" });
    openReview({ applai: [scan] });

    fireEvent.click(await header().findByRole("button", { name: CHIP }));

    const [item] = within(screen.getByRole("list", { name: fr["services.errors"] })).getAllByRole("listitem");
    expect(item?.textContent).toContain(
      "LinkedIn, offre 562 : Le service LinkedIn MCP s’est arrêté. LinkedIn, offre 563 : Le service LinkedIn MCP a échoué (ValueError).",
    );
    expect(item?.textContent).toContain(fill(fr["message.linkedin_scan_stopped"], { detail: "3" }));
    expect(ENGLISH.test(item?.textContent ?? "")).toBe(false);
  });
});

describe("the scan bar while a scan runs", () => {
  it("outlines the active service thickly, the others used thinly, and an Outlook that has no count", async () => {
    let running = true;
    fakeApi({
      ...reviewRoutes(),
      "GET /api/scan": () =>
        aScan(
          running
            ? {
                running: true,
                active_service: "alert_linkedin",
                services_used: ["mailbox", "alert_linkedin"],
                last_24h: { alert_linkedin: 12 },
              }
            : { last_24h: { alert_linkedin: 12 } },
        ),
      ...servicesRoutes(),
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<App />);

    const linkedin = (await scanBar().findByText("LinkedIn 12")).closest("li");
    expect(linkedin?.getAttribute("data-use")).toBe("active");
    expect(linkedin?.className).toContain("animate-pulse");
    const outlook = scanBar().getByText(fr["settings.service.mailbox"]).closest("li");
    expect(outlook?.getAttribute("data-use")).toBe("used");
    expect(outlook?.className).not.toContain("animate-pulse");

    running = false;
    await act(() => vi.advanceTimersByTimeAsync(3_000));

    expect(scanBar().queryByText(fr["settings.service.mailbox"])).toBeNull();
    const done = scanBar().getByText("LinkedIn 12").closest("li");
    expect(done?.getAttribute("data-use")).toBeNull();
  });

  it("shows a Stop button and the logos of the services used", async () => {
    let stopping = false;
    const calls = fakeApi({
      ...reviewRoutes(),
      "GET /api/scan": () =>
        aScan({
          running: true,
          stopping,
          active_service: "alert_linkedin",
          services_used: ["mailbox", "alert_hellowork", "alert_linkedin", "triage"],
        }),
      "POST /api/scan/stop": () => {
        stopping = true;
        return new Response(null, { status: 204 });
      },
      ...servicesRoutes(),
    });
    render(<App />);

    const bar = scanBar();
    const stop = (await bar.findByRole("button", { name: fr["scan.stop"] })) as HTMLButtonElement;
    const region = screen.getByRole("region", { name: fr["scan.label"] });
    const logos = [...region.querySelectorAll("[data-logo]")].map((el) => el.getAttribute("data-logo"));
    expect(logos).toEqual(["mailbox", "alert_hellowork", "alert_linkedin", "claude"]);

    fireEvent.click(stop);

    expect(await bar.findByRole("button", { name: fr["scan.stopping"] })).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST" && c.path === "/api/scan/stop")).toHaveLength(1);
  });

  it("hides the Stop button and the services used when no scan is running", async () => {
    fakeApi({ ...reviewRoutes(), ...servicesRoutes() });
    render(<App />);

    await scanBar().findByText(/^Dernière recherche /);
    expect(scanBar().queryByRole("button", { name: fr["scan.stop"] })).toBeNull();
    const region = screen.getByRole("region", { name: fr["scan.label"] });
    expect(region.querySelectorAll("[data-logo]")).toHaveLength(0);
  });

  it("keeps Stop usable if stopping fails", async () => {
    fakeApi({
      ...reviewRoutes({}, aScan({ running: true, services_used: ["mailbox"], active_service: "mailbox" })),
      "POST /api/scan/stop": new Response("error", { status: 500 }),
      ...servicesRoutes(),
    });
    render(<App />);

    const stop = (await scanBar().findByRole("button", { name: fr["scan.stop"] })) as HTMLButtonElement;
    fireEvent.click(stop);

    await act(() => Promise.resolve());
    expect((await scanBar().findByRole("button", { name: fr["scan.stop"] }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("the header's chip stays fresh", () => {
  const servicesCalls = (calls: { method: string; path: string }[]) =>
    calls.filter((call) => call.method === "GET" && call.path === "/api/services").length;

  /** The services answer green first, then red: a service that failed since the page opened. */
  async function openGreenThenRed(scan: () => ReturnType<typeof aScan> = () => aScan()) {
    let asked = 0;
    const calls = fakeApi({
      ...reviewRoutes(),
      "GET /api/scan": scan,
      "GET /api/services": () =>
        servicesRoutes(asked++ === 0 ? { sites: [aService()] } : { mailbox: [red] })["GET /api/services"],
    });
    render(<App />);
    await header().findByRole("img", { name: fr["services.green"] });
    return calls;
  }

  it("fetches the services again when the window regains focus", async () => {
    const calls = await openGreenThenRed();
    expect(servicesCalls(calls)).toBe(1);

    fireEvent.focus(window);

    const name = fill(fr["services.red"], { names: fr["settings.service.mailbox"] });
    expect(await header().findByRole("button", { name })).toBeTruthy();
    expect(servicesCalls(calls)).toBe(2);
  });

  it("fetches the services again every 60 s while the page is visible", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const calls = await openGreenThenRed();

    await act(() => vi.advanceTimersByTimeAsync(59_000));
    expect(servicesCalls(calls)).toBe(1);
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(servicesCalls(calls)).toBe(2);
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(servicesCalls(calls)).toBe(3);
  });

  it("fetches the services again when a scan ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let running = true;
    const calls = await openGreenThenRed(() => aScan({ running }));
    expect(servicesCalls(calls)).toBe(1);

    running = false;
    await act(() => vi.advanceTimersByTimeAsync(3_000));

    const name = fill(fr["services.red"], { names: fr["settings.service.mailbox"] });
    expect(await header().findByRole("button", { name })).toBeTruthy();
    expect(servicesCalls(calls)).toBe(2);
  });
});
