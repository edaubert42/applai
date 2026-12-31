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
const red = aService({ id: "mailbox", state: "red", hint: "Run applai mail login." });
/** The bell's accessible name when it counts one notice not seen. */
const ONE = `${fr["notices.title"]} (1)`;

/** The sentences of the LinkedIn card of the bell's panel, its stack unfolded. */
async function linkedinSentences() {
  fireEvent.click(await header().findByRole("button", { name: ONE }));
  const card = screen.getByRole("listitem", { name: "LinkedIn" });
  const stack = within(card).queryByRole("button", { expanded: false });
  if (stack) fireEvent.click(stack);
  return [...card.querySelectorAll("[data-sentence]")].map((item) => item.textContent);
}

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

  it("words each LinkedIn error of the last scan on the LinkedIn card", async () => {
    const scan = aScan({ last_scan: { ...aScan().last_scan!, errors } });
    fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes() });
    render(<App />);

    const items = await linkedinSentences();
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
    "words the stop %s once on the LinkedIn card, with where to resume",
    async (code) => {
      const scan = aScan({ last_scan: { ...aScan().last_scan!, errors: [code] } });
      const linkedin = aService({ id: "alert_linkedin", state: "red", hint: code, last_error: code, stop_id: 1 });
      fakeApi({ ...reviewRoutes({}, scan), ...servicesRoutes({ sites: [linkedin] }) });
      render(<App />);

      const sentence = fr[`message.${code}`];
      expect(sentence).toContain("« Reprendre » (Réglages, Sources, LinkedIn)");
      expect(await linkedinSentences()).toEqual([sentence]);
    },
  );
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

describe("the header's bell stays fresh", () => {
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
    await act(() => new Promise((resolve) => setTimeout(resolve)));
    return calls;
  }

  it("fetches the services again when the window regains focus", async () => {
    const calls = await openGreenThenRed();
    expect(servicesCalls(calls)).toBe(1);

    fireEvent.focus(window);

    expect(await header().findByRole("button", { name: ONE })).toBeTruthy();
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

    expect(await header().findByRole("button", { name: ONE })).toBeTruthy();
    expect(servicesCalls(calls)).toBe(2);
  });
});
