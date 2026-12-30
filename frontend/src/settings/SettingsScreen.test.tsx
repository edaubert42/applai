import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Service } from "../api";
import { aService, aWritingRule, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => vi.unstubAllGlobals());

const services = {
  sites: [aService({ id: "alert_wttj" })],
  agents: [aService({ id: "triage", state: "orange", hint: "claude_login", model: "claude-haiku-5-5" })],
  mailbox: [aService({ id: "mailbox", state: "red", last_error: "Outlook refused the token.", hint: "mail_login" })],
  applai: [aService({ id: "scan" })],
};

type Section = "general" | "writing" | "sources" | "agents" | "applai";

const sidebar = (words: typeof fr | typeof en = fr) => within(screen.getByRole("navigation", { name: words["settings.sections"] }));

/** Réglages in `language`, opened on the sidebar entry `section` (Sources by default, where most services are). */
async function openPage(language: "fr" | "en" = "fr", routes: Parameters<typeof fakeApi>[0] = servicesRoutes(services), section: Section = "sources") {
  const calls = fakeApi({ ...reviewRoutes(), ...routes });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.settings"] }));
  if (language === "en") fireEvent.click(screen.getByRole("button", { name: fr["language.en"] }));
  const words = language === "en" ? en : fr;
  await openSection(section, words);
  return { calls, words };
}

/** Clicks a sidebar entry, and waits for the services when that section lists some. */
async function openSection(section: Section, words: typeof fr | typeof en = fr) {
  fireEvent.click(sidebar(words).getByRole("button", { name: words[`settings.section.${section}`] }));
  if (section === "sources" || section === "agents" || section === "applai") await screen.findAllByRole("region");
}

describe("the Settings page", () => {
  it("tells the extension, once the language chosen is stored", async () => {
    await openPage("fr", servicesRoutes(services), "general");
    const stored: (string | null)[] = [];
    const post = vi.spyOn(window, "postMessage").mockImplementation((message: { type: string }) => {
      if (message.type === "applai-language") stored.push(localStorage.getItem("applai.language"));
    });

    fireEvent.click(screen.getByRole("button", { name: fr["language.en"] }));

    expect(stored).toEqual(["en"]);
    expect(post).toHaveBeenCalledWith({ type: "applai-language" }, window.location.origin);
    post.mockRestore();
    localStorage.removeItem("applai.language");
  });

  it.each(["fr", "en"] as const)(
    "shows each service with its state as a light and, when not green, its sentence, in %s",
    async (language) => {
      const { words } = await openPage(language);

      const rowOf = (category: string) => within(within(screen.getByRole("region", { name: category })).getByRole("listitem"));
      // The state is a light named by its words, in the state's color; the words are nowhere on screen.
      const light = (row: ReturnType<typeof rowOf>, state: "green" | "orange" | "red") => {
        const said = words[`settings.state.${state}`];
        const image = row.getByRole("img", { name: said });
        expect(image.getAttribute("title")).toBe(said);
        expect(image.className).toContain(`bg-status-${state}`);
        expect(row.queryByText(said)).toBeNull();
      };

      const site = rowOf(words["settings.category.sites"]);
      expect(site.getByText(words["settings.service.alert_wttj"])).toBeTruthy();
      light(site, "green");
      expect(site.queryByText(/\./)).toBeNull();

      const mail = rowOf(words["settings.category.mailbox"]);
      expect(mail.getByText(words["settings.service.mailbox"])).toBeTruthy();
      light(mail, "red");
      expect(mail.getByText(words["settings.hint.mail_login"])).toBeTruthy();

      await openSection("agents", words);
      const agent = rowOf(words["settings.category.agents"]);
      expect(agent.getByText(words["settings.service.triage"])).toBeTruthy();
      light(agent, "orange");
      expect(agent.getByText(`Haiku 5.5 · ${words["settings.hint.claude_login"]}`)).toBeTruthy();

      await openSection("applai", words);
      const applai = rowOf(words["settings.category.applai"]);
      expect(applai.getByText(words["settings.service.scan"])).toBeTruthy();
      light(applai, "green");
    },
  );

  it.each(["fr", "en"] as const)("opens on Général, and shows the writing rules only once Rédaction is clicked, in %s", async (language) => {
    const rule = aWritingRule({ text: "style direct" });
    const { words } = await openPage(language, servicesRoutes(services, [rule]), "general");
    const main = within(screen.getByRole("main"));

    expect(main.getByRole("heading", { level: 2, name: words["settings.appearance"] })).toBeTruthy();
    expect(main.getByRole("heading", { level: 2, name: words["settings.language"] })).toBeTruthy();
    expect(main.queryByRole("heading", { level: 2, name: words["settings.cv"] })).toBeNull();
    expect(main.queryByRole("combobox", { name: words["settings.cv.title"] })).toBeNull();
    expect(main.queryByRole("heading", { level: 2, name: words["settings.rules"] })).toBeNull();
    expect(main.queryByText("style direct")).toBeNull();

    await openSection("writing", words);

    expect(await main.findByText("style direct")).toBeTruthy();
    expect(main.getByRole("heading", { level: 2, name: words["settings.rules"] })).toBeTruthy();
  });

  it.each(["fr", "en"] as const)("lists the five entries and marks the shown one as current, showing only its section, in %s", async (language) => {
    const { words } = await openPage(language, servicesRoutes(services, [aWritingRule()]), "general");
    const main = within(screen.getByRole("main"));
    const headings = () => main.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
    const entries = sidebar(words).getAllByRole("button");
    const sections: Section[] = ["general", "writing", "sources", "agents", "applai"];
    const shown: Record<Section, string[]> = {
      general: [words["settings.appearance"], words["settings.language"]],
      writing: [words["settings.rules"]],
      sources: [words["settings.category.sites"], words["settings.category.mailbox"]],
      agents: [words["settings.category.agents"]],
      applai: [words["settings.category.applai"]],
    };

    expect(entries.map((entry) => entry.textContent)).toEqual(sections.map((id) => words[`settings.section.${id}`]));
    for (const id of sections) {
      await openSection(id, words);
      expect(entries.map((entry) => entry.getAttribute("aria-current"))).toEqual(sections.map((other) => (other === id ? "true" : null)));
      expect(headings()).toEqual(shown[id]);
    }
  });

  it("lists the sites and the mailbox in Sources, the agents in Agents, the applAI service then the extension and its reload in applAI", async () => {
    const lost = aService({ id: "extension", state: "red", hint: "reload_extension", connected: false });
    await openPage("fr", servicesRoutes({ ...services, sites: [lost, aService({ id: "alert_wttj" })] }));
    const names = (category: string) =>
      within(screen.getByRole("region", { name: category })).getAllByRole("listitem").map((row) => row.querySelector("h3")?.textContent);

    expect(names(fr["settings.category.sites"])).toEqual([fr["settings.service.alert_wttj"]]);
    expect(names(fr["settings.category.mailbox"])).toEqual([fr["settings.service.mailbox"]]);
    expect(screen.queryByRole("button", { name: fr["services.reload"] })).toBeNull();

    await openSection("agents");
    expect(names(fr["settings.category.agents"])).toEqual([fr["settings.service.triage"]]);

    await openSection("applai");
    expect(names(fr["settings.category.applai"])).toEqual([fr["settings.service.scan"], fr["settings.service.extension"]]);
    expect(screen.getAllByRole("button", { name: fr["services.reload"] })).toHaveLength(1);
  });

  it("shows every row of a category in the API's order, and an id with no name as written", async () => {
    const sites = [aService({ id: "alert_wttj" }), aService({ id: "alert_custom", state: "red", hint: "Wait for the next scan." })];
    await openPage("fr", servicesRoutes({ ...services, sites }));

    const rows = within(screen.getByRole("region", { name: fr["settings.category.sites"] })).getAllByRole("listitem");

    expect(rows.map((row) => row.querySelector("h3")?.textContent)).toEqual([fr["settings.service.alert_wttj"], "alert_custom"]);
  });

  it("gives each service its own block", async () => {
    const sites = [aService({ id: "alert_custom" }), aService({ id: "alert_wttj" })];
    await openPage("fr", servicesRoutes({ ...services, sites }));

    const region = within(screen.getByRole("region", { name: fr["settings.category.sites"] }));
    for (const row of region.getAllByRole("listitem")) expect(row.className).toMatch(/rounded-block border .*bg-surface/);
    expect(region.getByRole("list").className).not.toContain("border");
  });

  it("puts a logo before every service's name, its own for each service", async () => {
    const sites = [aService({ id: "extension" }), aService({ id: "alert_wttj" }), aService({ id: "alert_custom" })];
    const agents = [aService({ id: "triage" }), aService({ id: "drafting" })];
    const applai = [aService({ id: "scan" }), aService({ id: "backup" })];
    await openPage("fr", servicesRoutes({ ...services, sites, agents, applai }));

    const logosIn = async (section: Section, names: string[]) => {
      await openSection(section);
      return names.map((name) => {
        const row = screen.getByRole("heading", { name, level: 3 }).closest("li") as HTMLElement;
        return row.querySelector("[data-logo]")?.getAttribute("data-logo");
      });
    };
    const logos = [
      ...(await logosIn("sources", [fr["settings.service.alert_wttj"], fr["settings.service.mailbox"]])),
      ...(await logosIn("applai", [fr["settings.service.scan"], fr["settings.service.backup"], fr["settings.service.extension"]])),
    ];

    expect(logos.every(Boolean)).toBe(true);
    expect(new Set(logos).size).toBe(logos.length);
    const [triage, drafting] = await logosIn("agents", [fr["settings.service.triage"], fr["settings.service.drafting"]]);
    expect(triage).toBe(drafting);
    expect(await logosIn("sources", ["alert_custom"])).toEqual([expect.any(String)]);
  });

  it("opens from Réglages, the last item of the navigation", async () => {
    fakeApi({ ...reviewRoutes(), ...servicesRoutes(services) });
    render(<App />);
    const items = within(screen.getByRole("navigation", { name: fr["nav.label"] })).getAllByRole("button");
    const last = items[items.length - 1] as HTMLElement;

    expect(last.textContent).toBe(fr["nav.settings"]);
    fireEvent.click(last);

    expect(last.getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(fr["nav.settings"]);
    expect(sidebar().getByRole("button", { name: fr["settings.section.general"] }).getAttribute("aria-current")).toBe("true");
  });

  it.each(["fr", "en"] as const)("names every agent of the pipeline in %s", async (language) => {
    const ids = ["triage", "form_capture", "company_reader", "drafting", "cv_tailoring", "filling", "review", "prep_sheet", "training_feedback", "training_translation"] as const;
    const { words } = await openPage(language, servicesRoutes({ ...services, agents: ids.map((id) => aService({ id })) }), "agents");

    const rows = within(screen.getByRole("region", { name: words["settings.category.agents"] })).getAllByRole("listitem");

    expect(rows.map((row) => row.querySelector("h3")?.textContent)).toEqual(ids.map((id) => words[`settings.service.${id}`]));
  });

  it("has a sun and a moon for the theme, the language apart, and nothing that signs in or sends", async () => {
    const { calls } = await openPage("fr", servicesRoutes(services), "general");
    const main = within(screen.getByRole("main"));
    const group = (name: string) => within(main.getByRole("group", { name })).getAllByRole("button");
    const pressed = (button: HTMLElement) => button.getAttribute("aria-pressed");

    const theme = group(fr["settings.appearance"]);
    expect(theme.map((button) => button.textContent)).toEqual([fr["theme.light"], fr["theme.dark"]]);
    expect(theme.map((button) => button.querySelector("svg")?.getAttribute("data-icon"))).toEqual(["sun", "moon"]);
    expect(theme.map(pressed)).toEqual(["false", "true"]);
    const language = group(fr["settings.language"]);
    expect(language.map((button) => button.textContent)).toEqual([fr["language.fr"], fr["language.en"]]);
    expect(language.map(pressed)).toEqual(["true", "false"]);
    expect(main.getAllByRole("button").map((button) => button.textContent)).toEqual([
      ...(["general", "writing", "sources", "agents", "applai"] as const).map((id) => fr[`settings.section.${id}`]),
      fr["theme.light"], fr["theme.dark"], fr["language.fr"], fr["language.en"],
    ]);
    expect(main.queryAllByRole("link")).toEqual([]);
    expect(calls.filter((call) => call.method !== "GET")).toEqual([]);
  });

  it("shows a hint that is no code as sent", async () => {
    const hint = "extension_id must be 32 letters.";
    await openPage("fr", servicesRoutes({ ...services, sites: [aService({ id: "extension", state: "red", hint })] }), "applai");

    expect(within(screen.getByRole("main")).getByText(hint)).toBeTruthy();
  });

  it("tells the candidate when the services could not be loaded, in the sections that list services only", async () => {
    fakeApi(reviewRoutes());
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.settings"] }));

    expect(screen.queryByRole("alert")).toBeNull();
    for (const section of ["sources", "agents", "applai"] as const) {
      fireEvent.click(sidebar().getByRole("button", { name: fr[`settings.section.${section}`] }));
      expect((await screen.findByRole("alert")).textContent).toBe(fr["settings.error"]);
    }
    for (const section of ["general", "writing"] as const) {
      fireEvent.click(sidebar().getByRole("button", { name: fr[`settings.section.${section}`] }));
      expect(screen.queryByText(fr["settings.error"])).toBeNull();
    }
  });

  describe("the extension's Relancer button", () => {
    const lost = aService({ id: "extension", state: "red", hint: "reload_extension", connected: false });
    const back = aService({ id: "extension", state: "green", hint: null, connected: true });
    const main = () => within(screen.getByRole("main"));
    const extensionRow = () => within(main().getByText(fr["settings.service.extension"]).closest("li") as HTMLElement);
    const reloadButton = () => extensionRow().queryByRole("button", { name: fr["services.reload"] }) as HTMLButtonElement | null;
    const servicesAsked = (calls: { path: string }[]) => calls.filter((call) => call.path === "/api/services").length;

    /** Réglages with the extension's row as `shown.current` at each ask of /api/services, or a failure when it is null. */
    async function openWith(first: Service) {
      const shown: { current: Service | null } = { current: first };
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const opened = await openPage(
        "fr",
        {
          ...servicesRoutes(services),
          "GET /api/services": () =>
            shown.current ? { ...services, sites: [shown.current], agents: [], mailbox: [] } : new Response("err", { status: 500 }),
        },
        "applai",
      );
      await main().findByText(fr["settings.service.extension"]);
      return { ...opened, shown };
    }

    afterEach(() => {
      vi.useRealTimers();
      vi.restoreAllMocks();
    });

    it("shows on the extension's row when its hint is reload_extension, with the hint", async () => {
      await openWith(lost);

      expect(reloadButton()).not.toBeNull();
      expect(extensionRow().getByText(fr["settings.hint.reload_extension"])).toBeTruthy();
    });

    it("shows the hint set_extension_dir in French on the extension's row, with no Relancer button", async () => {
      await openWith(aService({ id: "extension", state: "orange", hint: "set_extension_dir", connected: true }));

      expect(extensionRow().getByText(fr["settings.hint.set_extension_dir"])).toBeTruthy();
      expect(fr["settings.hint.set_extension_dir"]).toContain("APPLAI_EXTENSION_DIR");
      expect(reloadButton()).toBeNull();
    });

    it.each(["open_site", "set_extension_id", null])("does not show for the hint %s", async (hint) => {
      await openWith(aService({ id: "extension", state: hint ? "red" : "green", hint, connected: true }));

      expect(reloadButton()).toBeNull();
    });

    it("posts the reload to the page's own window on a click, and sends nothing to applAI", async () => {
      const post = vi.spyOn(window, "postMessage");
      const { calls } = await openWith(lost);

      fireEvent.click(reloadButton() as HTMLButtonElement);

      expect(post.mock.calls).toEqual([[{ type: "applai-reload" }, window.location.origin]]);
      expect(calls.filter((call) => call.method !== "GET")).toEqual([]);
    });

    it("asks the services again 10 s later: still not connected, the row says so and keeps its hint", async () => {
      const { calls } = await openWith(lost);
      const before = servicesAsked(calls);

      fireEvent.click(reloadButton() as HTMLButtonElement);
      expect(reloadButton()?.disabled).toBe(true);
      await act(() => vi.advanceTimersByTimeAsync(9_000));
      expect(servicesAsked(calls)).toBe(before);
      await act(() => vi.advanceTimersByTimeAsync(1_000));

      expect(servicesAsked(calls)).toBe(before + 1);
      expect(await extensionRow().findByText(fr["services.reload.silent"])).toBeTruthy();
      expect(extensionRow().getByText(fr["settings.hint.reload_extension"])).toBeTruthy();
      expect(reloadButton()?.disabled).toBe(false);
    });

    it("shows the extension green, with no message, when it answers within 10 s", async () => {
      const { shown } = await openWith(lost);

      fireEvent.click(reloadButton() as HTMLButtonElement);
      shown.current = back;
      await act(() => vi.advanceTimersByTimeAsync(10_000));

      expect(await extensionRow().findByRole("img", { name: fr["settings.state.green"] })).toBeTruthy();
      expect(reloadButton()).toBeNull();
      expect(extensionRow().queryByText(fr["services.reload.silent"])).toBeNull();
    });

    it("says so when the services cannot be asked again, keeps the row, and a second click posts one more reload", async () => {
      const post = vi.spyOn(window, "postMessage");
      const { shown } = await openWith(lost);

      fireEvent.click(reloadButton() as HTMLButtonElement);
      shown.current = null;
      await act(() => vi.advanceTimersByTimeAsync(10_000));

      expect((await extensionRow().findByRole("alert")).textContent).toBe(fr["settings.error"]);
      expect(extensionRow().queryByText(fr["services.reload.silent"])).toBeNull();
      expect(extensionRow().getByRole("img", { name: fr["settings.state.red"] })).toBeTruthy();
      fireEvent.click(reloadButton() as HTMLButtonElement);
      expect(post.mock.calls).toEqual([
        [{ type: "applai-reload" }, window.location.origin],
        [{ type: "applai-reload" }, window.location.origin],
      ]);
    });
  });

  describe("the LinkedIn row stopped by a warning", () => {
    const CODES = ["linkedin_rate_limited", "linkedin_account_restricted", "linkedin_auth_required"] as const;
    const stopped = (code: string, stop_id = 4) =>
      aService({ id: "alert_linkedin", state: "red", hint: code, last_error: code, last_error_at: "2026-11-20T11:00:00Z", stop_id });
    const row = () => within(screen.getByRole("heading", { level: 3, name: "LinkedIn" }).closest("li") as HTMLElement);
    const endButton = (words: typeof fr | typeof en = fr) => row().queryByRole("button", { name: words["services.resume"] }) as HTMLButtonElement | null;

    it.each(CODES.flatMap((code) => [["fr", code], ["en", code]] as const))("says in %s what to do about %s, since when, with Reprendre", async (language, code) => {
      const { words } = await openPage(language, servicesRoutes({ ...services, sites: [stopped(code)] }));

      const sentence = words[`settings.hint.${code}`];
      expect(row().getByText(sentence)).toBeTruthy();
      expect(sentence).toContain(words["services.resume"]);
      expect(words[`message.${code}`]).toContain(words["services.resume"]);
      expect(new Set(CODES.map((other) => words[`settings.hint.${other}`])).size).toBe(CODES.length);
      const time = new Date("2026-11-20T11:00:00Z").toLocaleString(language, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
      expect(row().getByText(words["services.resume.since"].replace("{time}", time))).toBeTruthy();
      expect(row().getByRole("img", { name: words["settings.state.red"] })).toBeTruthy();
      expect(endButton(words)).not.toBeNull();
    });

    it("ends the stop shown on a click, once, and shows the row as applAI then says", async () => {
      let shown = stopped(CODES[0]);
      const { calls } = await openPage("fr", {
        ...servicesRoutes(services),
        "GET /api/services": () => ({ ...services, sites: [shown] }),
        "POST /api/linkedin/stops/4/resume": () => {
          shown = aService({ id: "alert_linkedin" });
          return new Response(null, { status: 204 });
        },
      });

      fireEvent.click(endButton() as HTMLButtonElement);
      fireEvent.click(endButton() as HTMLButtonElement);

      expect(await row().findByRole("img", { name: fr["settings.state.green"] })).toBeTruthy();
      expect(endButton()).toBeNull();
      expect(calls.filter((call) => call.method !== "GET").map((call) => call.path)).toEqual(["/api/linkedin/stops/4/resume"]);
    });

    it("stays stopped and says so when the click fails, and can be clicked again", async () => {
      await openPage("fr", {
        ...servicesRoutes({ ...services, sites: [stopped(CODES[1])] }),
        "POST /api/linkedin/stops/4/resume": new Response("err", { status: 500 }),
      });

      fireEvent.click(endButton() as HTMLButtonElement);

      expect((await row().findByRole("alert")).textContent).toBe(fr["services.resume.failed"]);
      expect(row().getByRole("img", { name: fr["settings.state.red"] })).toBeTruthy();
      await vi.waitFor(() => expect(endButton()?.disabled).toBe(false));
    });

    it("is not shown on a LinkedIn row that is red for another reason", async () => {
      await openPage("fr", servicesRoutes({ ...services, sites: [aService({ id: "alert_linkedin", state: "red", hint: "check_linkedin" })] }));

      expect(row().getByText(fr["settings.hint.check_linkedin"])).toBeTruthy();
      expect(endButton()).toBeNull();
    });
  });

  it.each(["fr", "en"] as const)("lists writing rules newest first, edits and deletes them in %s", async (language) => {
    const newer = aWritingRule({ id: 2, passage: "très motivé", text: "rester factuel", company: "Pivoine Analytics" });
    const older = aWritingRule({ id: 1, passage: "passionné par", text: "jamais ce genre de formule" });
    const { calls, words } = await openPage(
      language,
      {
        ...servicesRoutes(services, [newer, older]),
        "PATCH /api/writing-rules/2": { ...newer, text: "éviter les formules vagues" },
        "DELETE /api/writing-rules/1": new Response(null, { status: 204 }),
      },
      "writing",
    );

    const section = within((await screen.findByRole("heading", { level: 2, name: words["settings.rules"] })).closest("section") as HTMLElement);
    const items = section.getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]?.textContent).toContain("très motivé");
    expect(items[0]?.textContent).toContain("Pivoine Analytics");
    expect(items[1]?.textContent).toContain("passionné par");

    fireEvent.click(within(items[0] as HTMLElement).getByRole("button", { name: words["settings.rules.edit"] }));
    fireEvent.change(section.getByLabelText(words["settings.rules.text"]), { target: { value: "éviter les formules vagues" } });
    fireEvent.click(section.getByRole("button", { name: words["settings.rules.save"] }));
    await vi.waitFor(() => expect(section.queryByLabelText(words["settings.rules.text"])).toBeNull());
    expect(section.getByText("éviter les formules vagues")).toBeTruthy();

    fireEvent.click(within(section.getAllByRole("listitem")[1] as HTMLElement).getByRole("button", { name: words["settings.rules.delete"] }));
    await vi.waitFor(() => expect(section.getAllByRole("listitem")).toHaveLength(1));
    expect(calls.filter((call) => call.method !== "GET")).toEqual([
      { method: "PATCH", path: "/api/writing-rules/2", body: { text: "éviter les formules vagues" } },
      { method: "DELETE", path: "/api/writing-rules/1", body: undefined },
    ]);
  });

  it.each(["fr", "en"] as const)("shows a general rule as such and adds one through the field in %s", async (language) => {
    const fromRemark = aWritingRule({ id: 1 });
    const general = aWritingRule({ id: 2, passage: "", text: "partir de la lettre de base", application_id: null, title: null, company: null });
    const added = aWritingRule({ id: 3, passage: "", text: "écrire « Cordialement, »", application_id: null, title: null, company: null });
    const { calls, words } = await openPage(language, { ...servicesRoutes(services, [general, fromRemark]), "POST /api/writing-rules": added }, "writing");

    const section = within((await screen.findByRole("heading", { level: 2, name: words["settings.rules"] })).closest("section") as HTMLElement);
    const items = section.getAllByRole("listitem");
    expect(items[0]?.textContent).toContain(words["settings.rules.general"]);
    expect(items[0]?.textContent).not.toContain("«  »");
    expect(items[1]?.textContent).not.toContain(words["settings.rules.general"]);
    expect(items[1]?.textContent).toContain("Brindille Logistique");

    const add = section.getByRole("button", { name: words["settings.rules.add"] }) as HTMLButtonElement;
    expect(add.disabled).toBe(true);
    fireEvent.change(section.getByLabelText(words["settings.rules.new"]), { target: { value: "  écrire « Cordialement, » " } });
    fireEvent.click(add);
    await vi.waitFor(() => expect(section.getAllByRole("listitem")).toHaveLength(3));
    expect(section.getAllByRole("listitem")[0]?.textContent).toContain("écrire « Cordialement, »");
    expect((section.getByLabelText(words["settings.rules.new"]) as HTMLTextAreaElement).value).toBe("");
    expect(calls.filter((call) => call.method !== "GET")).toEqual([
      { method: "POST", path: "/api/writing-rules", body: { text: "écrire « Cordialement, »" } },
    ]);
  });

  it("keeps the new rule's text and adds it once when adding fails then is retried", async () => {
    const added = aWritingRule({ id: 3, passage: "", text: "style direct", application_id: null, title: null, company: null });
    let fail = true;
    const { calls } = await openPage(
      "fr",
      { ...servicesRoutes(services, []), "POST /api/writing-rules": () => (fail ? new Response("err", { status: 500 }) : added) },
      "writing",
    );
    const section = within((await screen.findByRole("heading", { level: 2, name: fr["settings.rules"] })).closest("section") as HTMLElement);
    await section.findByText(fr["settings.rules.none"]);

    fireEvent.change(section.getByLabelText(fr["settings.rules.new"]), { target: { value: "style direct" } });
    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.add"] }));
    expect((await section.findByRole("alert")).textContent).toBe(fr["settings.rules.action_failed"]);
    expect(section.queryAllByRole("listitem")).toHaveLength(0);
    expect((section.getByLabelText(fr["settings.rules.new"]) as HTMLTextAreaElement).value).toBe("style direct");

    fail = false;
    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.add"] }));
    await vi.waitFor(() => expect(section.getAllByRole("listitem")).toHaveLength(1));
    expect(section.queryByRole("alert")).toBeNull();
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(2);
  });

  it.each([
    ["without", [] as number[]],
    ["with", [3]],
  ])("keeps a rule added before the rules load, shown once, when the load answers %s it", async (_, ids) => {
    const older = aWritingRule({ id: 1 });
    const added = aWritingRule({ id: 3, passage: "", text: "style direct", application_id: null, title: null, company: null });
    let answerLoad: (rules: unknown) => void = () => {};
    await openPage(
      "fr",
      {
        "GET /api/services": services,
        "GET /api/writing-rules": () => new Promise((resolve) => { answerLoad = resolve; }),
        "POST /api/writing-rules": added,
      },
      "writing",
    );
    const section = within((await screen.findByRole("heading", { level: 2, name: fr["settings.rules"] })).closest("section") as HTMLElement);

    fireEvent.change(section.getByLabelText(fr["settings.rules.new"]), { target: { value: "style direct" } });
    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.add"] }));
    await section.findByText("style direct");
    answerLoad([...(ids.includes(3) ? [added] : []), older]);

    await vi.waitFor(() => expect(section.getAllByRole("listitem")).toHaveLength(2));
    expect(section.getAllByText("style direct")).toHaveLength(1);
    expect(section.getAllByRole("listitem")[0]?.textContent).toContain("style direct");
  });

  it("shows an error when writing rules fail to load, edit or delete, and keeps state for retry", async () => {
    await openPage("fr", { "GET /api/services": services, "GET /api/writing-rules": new Response("err", { status: 500 }) }, "writing");
    expect((await screen.findByRole("alert")).textContent).toBe(fr["settings.rules.error"]);
    cleanup();

    const rule = aWritingRule();
    let failPatch = true;
    let failDelete = true;
    await openPage(
      "fr",
      {
        ...servicesRoutes(services, [rule]),
        "PATCH /api/writing-rules/1": () => (failPatch ? new Response("err", { status: 500 }) : { ...rule, text: "style direct" }),
        "DELETE /api/writing-rules/1": () => (failDelete ? new Response("err", { status: 500 }) : new Response(null, { status: 204 })),
      },
      "writing",
    );
    const section = within((await screen.findByRole("heading", { level: 2, name: fr["settings.rules"] })).closest("section") as HTMLElement);
    await section.findByText(rule.text);

    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.edit"] }));
    fireEvent.change(section.getByLabelText(fr["settings.rules.text"]), { target: { value: "style direct" } });
    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.save"] }));
    expect((await section.findByRole("alert")).textContent).toBe(fr["settings.rules.action_failed"]);

    failPatch = false;
    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.save"] }));
    await vi.waitFor(() => expect(section.queryByLabelText(fr["settings.rules.text"])).toBeNull());
    expect(section.getByText("style direct")).toBeTruthy();

    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.delete"] }));
    expect((await section.findByRole("alert")).textContent).toBe(fr["settings.rules.action_failed"]);
    expect(section.getByText("style direct")).toBeTruthy();

    failDelete = false;
    fireEvent.click(section.getByRole("button", { name: fr["settings.rules.delete"] }));
    expect(await section.findByText(fr["settings.rules.none"])).toBeTruthy();
  });
});
