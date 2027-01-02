import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Applications, Row } from "../api";
import { aFormReview, aRound, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import fr from "../locales/fr.json";

beforeEach(() => vi.stubEnv("TZ", "Europe/Paris"));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const AT = "2026-12-16T09:30:00Z";
const day = new Date(AT).toLocaleDateString("fr", { day: "numeric", month: "short" });
const TITLE = "Agent de transit";
const app = (more: Partial<Row> = {}) => aRow({ id: 4, offer_id: 4, title: TITLE, state: "sent", ...more });

async function open(toggle: "sent" | "in_process" | "ended", groups: Partial<Applications>, routes: Parameters<typeof fakeApi>[0] = {}) {
  localStorage.setItem("applai.toggle", toggle);
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes(groups),
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state: "sent", title: TITLE }),
    ...routes,
  });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
  await screen.findAllByRole("region");
  return calls;
}
/** An offer of the old workflow: no application, its Notion status as written. */
const old = (state: string) => app({ id: null, origin: "old_workflow", state, changed_at: "2026-11-07T12:00:00Z", sent_on: "2026-11-07" });
const li = (title = TITLE) => screen.getByRole("heading", { level: 3, name: title }).closest("li") as HTMLElement;
const menu = (title = TITLE) => within(li(title)).getByLabelText(fr["applications.more"]).closest("details") as HTMLElement;
const actions = (title = TITLE) => [...menu(title).querySelectorAll("a, button")].map((item) => item.textContent);
/** What the row says, the closed menu left out. */
const line = (title = TITLE) => {
  const copy = li(title).cloneNode(true) as HTMLElement;
  copy.querySelector("details")?.remove();
  return copy.textContent;
};

describe("a line of Sent, In process or Ended", () => {
  it("holds the logo, company, title, contract type, last change and More actions, a long title cut", async () => {
    const title = "Ingénieur logistique, plateforme de tri et de préparation des commandes de nuit";
    await open("sent", { sent: [app({ title, contract_type: "permanent", tab_open: false, form_url: "https://example.org/f", logo: "brindille.png" })] });

    const changed = new Date("2026-11-20T09:30:00Z").toLocaleString("fr", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    expect(line(title)).toBe(`Brindille Logistique${title}${fr["contract.permanent"]}${changed}`);
    expect(within(li(title)).getByRole("img").getAttribute("src")).toBe("/api/logos/brindille.png");
    const text = within(li(title)).getByRole("button", { name: title });
    expect([text.getAttribute("title"), text.classList.contains("truncate")]).toEqual([title, true]);
    expect(menu(title)).toBeTruthy();
  });

  it.each([
    ["by its Notion day alone, which has no time", "2026-11-07T12:00:00Z", "2026-11-07", "7 nov."],
    ["with no Notion day, by its last change and its time", "2026-11-07T09:30:00Z", null, "7 nov., 10:30"],
  ])("dates an old workflow row %s", async (_, changed_at, sent_on, shown) => {
    await open("sent", { sent: [app({ id: null, origin: "old_workflow", state: "Refus", contract_type: null, logo: "brindille.png", changed_at, sent_on })] });

    expect(line()).toBe(`Brindille Logistique${TITLE}${shown}`);
  });

  it.each([
    ["ended", { refused: [old("Non retenue")] }],
    ["in_process", { interviews: [old("Entretien")] }],
    ["in_process", { exchanges: [old("Échange")] }],
  ] as const)("offers only the offer's page on an old workflow row in %s: it has no application", async (toggle, groups) => {
    await open(toggle, groups as unknown as Partial<Applications>);

    expect(actions()).toEqual([fr["applications.offer"]]);
    expect(within(li()).queryByRole("button", { name: TITLE })).toBeNull();
    expect(line()).toContain("7 nov.");
  });

  it("opens the panel from its title, which takes the focus back; a row with no panel has a plain title", async () => {
    await open("sent", { sent: [app(), app({ id: null, offer_id: 9, title: "Cariste", state: "Candidature envoyée" })] });
    const title = within(li()).getByRole("button", { name: TITLE });

    fireEvent.click(title);
    const side = within(await screen.findByRole("complementary"));
    fireEvent.click(side.getByRole("button", { name: fr["validation.preview.close"] }));

    expect(document.activeElement).toBe(title);
    expect(within(li("Cariste")).queryByRole("button", { name: "Cariste" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Voir l’envoi" })).toBeNull();
  });

  it.each([
    ["an interview with no round", "in_process", { interviews: [app({ interview_at: AT })] }, "applications.interview"],
    ["an exchange", "in_process", { exchanges: [app({ exchange_at: AT })] }, "applications.exchange"],
    ["a refused one", "ended", { refused: [app({ state: "refused", interview_at: AT })] }, "applications.refuse"],
    ["a sent one", "sent", { sent: [app()] }, null],
    ["one with a round", "in_process", { interviews: [app({ interview_at: AT, rounds: [aRound({})], round_position: 1, round_count: 1 })] }, null],
    ["a dropped one", "ended", { dropped: [app({ state: "dropped", exchange_at: AT })] }, null],
    ["an archived one", "ended", { archived: [app({ id: null, state: null })] }, null],
    ["an old workflow row refused in Notion", "ended", { refused: [old("Non retenue")] }, "applications.refuse"],
    ["one in an interview there", "in_process", { interviews: [old("Entretien")] }, "applications.interview"],
    ["one in touch with the company there", "in_process", { exchanges: [old("Échange")] }, "applications.exchange"],
    ["one sent there", "sent", { sent: [old("Candidature envoyée")] }, null],
  ] as const)("has the kind's mark on %s only where a reply ended there", async (_, toggle, groups, key) => {
    await open(toggle, groups as unknown as Partial<Applications>);

    const mark = li().querySelector("[data-mark]");
    expect(mark?.textContent ?? null).toBe(key && fr[key]);
    expect(mark ? mark.querySelector("svg") : null).toEqual(key ? expect.anything() : null);
  });

  it.each([
    ["a sent one", "sent", { sent: [app({ form_url: "https://example.org/f" })] },
      ["applications.interview", "applications.exchange", "applications.refuse", "applications.archive", "applications.offer", "applications.form", "trace.open"]],
    ["one with an interview and an exchange", "in_process", { interviews: [app({ interview_at: AT, exchange_at: AT })] },
      ["applications.interview_undo", "applications.refuse", "applications.archive", "applications.offer", "trace.open"]],
    ["a refused one", "ended", { refused: [app({ state: "refused" })] }, ["applications.refuse_undo", "applications.offer", "trace.open"]],
    ["a dropped one", "ended", { dropped: [app({ state: "dropped" })] }, ["applications.rescue.open", "applications.offer", "trace.open"]],
    ["an archived one", "ended", { archived: [app({ id: null, state: null })] }, ["applications.offer"]],
  ] as const)("puts every action of %s behind More actions", async (_, toggle, groups, keys) => {
    await open(toggle, groups as unknown as Partial<Applications>);

    expect(actions()).toEqual(keys.map((key) => fr[key]));
    expect(li().querySelectorAll("a, button")).toHaveLength(keys.length + (li().querySelector("h3 button") ? 1 : 0));
  });

  const round = (more: Parameters<typeof aRound>[0]) => ({ rounds: [aRound(more)], round_position: 1, round_count: 3, interview_at: AT });
  it.each([
    ["a round to come", { ...round({ starts_at: "2027-01-14T14:00:00Z" }), process: "upcoming" }, "Étape 1 sur 3", /jeudi 14 janv\.\D+15:00$/],
    ["a round to schedule", { ...round({}), process: "to_schedule" }, "Étape 1 sur 3", /À planifier$/],
    ["a company to answer", { ...round({ status: "done", starts_at: AT }), process: "waiting" }, "Étape 1 sur 3", /En attente$/],
    ["an interview with no round", { interview_at: AT }, "Entretien", new RegExp(`Noté le ${day}$`)],
    ["an exchange", { exchange_at: AT }, "Échange", new RegExp(`Depuis le ${day}$`)],
  ] as const)("says in In process where it stands and when: %s", async (_, more, place, when) => {
    await open("in_process", { interviews: [app({ contract_type: "permanent", ...(more as Partial<Row>) })] });

    expect(within(li()).getByText(place)).toBeTruthy();
    expect(line()).toMatch(when);
    expect(line()).not.toContain(fr["contract.permanent"]);
  });

  it.each([
    ["time range", { starts_at: "2027-01-14T14:00:00Z", ends_at: "2027-01-14T15:30:00Z" }, /jeudi 14 janv\.\D+15:00\D+16:30$/],
    ["deadline", { ends_at: "2027-01-14T14:00:00Z" }, /jeudi 14 janv\.\D+15:00$/],
  ])("wraps a round's %s in its column, never cut", async (_, dates, whole) => {
    await open("in_process", { interviews: [app({ ...round(dates), process: "upcoming" })] });

    const time = li().querySelector("time") as HTMLElement;
    expect(time.textContent).toMatch(whole);
    expect(time.className).not.toMatch(/truncate|nowrap|overflow-hidden|line-clamp/);
  });

  it("keeps Done on the row of a round to record, which opens its debrief", async () => {
    let row = app({ ...round({ ends_at: AT }), process: "to_record" });
    await open("in_process", {}, {
      "GET /api/applications": () => applicationsRoutes({ interviews: [row] })["GET /api/applications"],
      "GET /api/applications/4/rounds": () => row.rounds,
      "PATCH /api/applications/4/rounds/1": () => {
        row = { ...row, process: "waiting", rounds: [aRound({ status: "done", ends_at: AT })] };
        return new Response(null, { status: 204 });
      },
    });
    const done = within(li()).getByRole("button", { name: fr["rounds.status.done"] });
    expect(done.closest("details")).toBeNull();

    fireEvent.click(done);

    const side = within(await screen.findByRole("complementary"));
    expect(await side.findByRole("button", { name: fr["debrief.later"] })).toBeTruthy();
  });

  it("shows the reasons of a dropped application in the contract type's place", async () => {
    await open("ended", { dropped: [app({ state: "dropped", contract_type: "permanent", reasons: ["location", "salary"] })] });

    expect(line()).toContain(`${fr["reason.location"]}, ${fr["reason.salary"]}`);
    expect(line()).not.toContain(fr["contract.permanent"]);
  });

  it("shows a probable refusal with its Confirm and a duplicate under the row", async () => {
    await open("sent", { sent: [app({ refusal_quote: "pas de suite", duplicate_of: { id: 2, title: "Cariste", company: "Quai Nord" } })] });

    expect(within(li()).getByText(fr["applications.refusal.probable"].replace("{quote}", "pas de suite"))).toBeTruthy();
    const confirm = within(li()).getByRole("button", { name: fr["applications.refusal.confirm"] });
    expect(confirm.closest("details")).toBeNull();
    expect(within(li()).getByText(fr["applications.duplicate_of"].replace("{title}", "Cariste").replace("{company}", "Quai Nord"))).toBeTruthy();
  });

  it("keeps the same columns on every line, filled or not, Done on their left", async () => {
    await open("in_process", {
      interviews: [
        app({ ...round({ ends_at: AT }), process: "to_record" }),
        app({ id: 5, offer_id: 5, title: "Cariste", interview_at: AT }),
      ],
    });
    const columns = (title: string) => {
      const cells = [...(li(title).querySelector("h3")?.parentElement?.children ?? [])];
      return cells.slice(cells.findIndex((cell) => cell.tagName === "H3") + 1).map((cell) => cell.tagName);
    };

    expect(columns(TITLE)).toEqual(["BUTTON", "SPAN", "TIME", "DETAILS"]);
    expect(columns("Cariste")).toEqual(["SPAN", "TIME", "DETAILS"]);
    cleanup();
    await open("sent", { sent: [app({ title: "Magasinier", contract_type: null })] });
    expect(columns("Magasinier")).toEqual(["SPAN", "TIME", "DETAILS"]);
  });

  it.each([
    ["past", "2027-01-12", 1],
    ["not given or not past", null, 0],
  ])("says under the row that their answer date has passed: %s", async (_, late, shown) => {
    await open("in_process", { interviews: [app({ ...round({ status: "done" }), process: "waiting", answer_late: late })] });

    const said = fr["rounds.hint.answer_late"].replace("{day}", "12 janvier 2027");
    expect(within(li()).queryAllByText(said)).toHaveLength(shown);
  });

  it.each([
    ["applications.interview", "interview", "applications.interview_failed"],
    ["applications.exchange", "exchange", "applications.exchange_failed"],
    ["applications.refuse", "refusal", "applications.refuse_failed"],
  ] as const)("says outside the closed menu that %s failed, and one more click retries it", async (name, path, failure) => {
    let tries = 0;
    const calls = await open("sent", { sent: [app()] }, {
      [`POST /api/applications/4/${path}`]: () => new Response(null, { status: tries++ === 0 ? 500 : 204 }),
    });
    const action = within(menu()).getByRole("button", { name: fr[name] });

    fireEvent.click(action);

    const alert = await within(li()).findByRole("alert");
    expect([alert.textContent, alert.closest("details"), menu().hasAttribute("open")]).toEqual([fr[failure], null, false]);
    expect(within(menu()).getByRole("button", { name: fr[name] })).toBeTruthy(); // the row did not move
    fireEvent.click(action);
    await vi.waitFor(() => expect(within(li()).queryByRole("alert")).toBeNull());
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(2);
  });

  it("asks under the row before Rescue, keeps the row dropped when it fails, and rescues on one more try", async () => {
    let tries = 0;
    const calls = await open("ended", { dropped: [app({ state: "dropped" })] }, {
      "POST /api/applications/4/rescue": () => new Response(null, { status: tries++ === 0 ? 500 : 204 }),
    });
    fireEvent.click(within(menu()).getByRole("button", { name: fr["applications.rescue.open"] }));
    expect(within(li()).getByText(fr["applications.rescue.question"]).closest("details")).toBeNull();
    const confirm = within(li()).getByRole("button", { name: fr["applications.rescue.confirm"] });
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);

    fireEvent.click(confirm);

    expect((await within(li()).findByRole("alert")).textContent).toBe(fr["applications.rescue.failed"]);
    fireEvent.click(confirm);
    await vi.waitFor(() => expect(calls.filter((call) => call.method === "GET" && call.path === "/api/applications")).toHaveLength(2));
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(2);
  });

  it("leaves the receipt, refusal, exchange and interview lines to the panel", async () => {
    await open("ended", { refused: [app({ state: "refused", acknowledged_at: AT, exchange_at: AT, interview_at: AT, refusal_quote: "pas de suite", refusal_received_at: AT })] });
    const lines = [
      fr["applications.acknowledged"].replace("{day}", day),
      fr["applications.exchanged"].replace("{day}", day),
      fr["applications.interviewed"].replace("{day}", day),
      fr["applications.refusal.received"].replace("{day}", day).replace("{quote}", "pas de suite"),
    ];
    for (const said of lines) expect(line()).not.toContain(said);

    fireEvent.click(within(li()).getByRole("button", { name: TITLE }));

    const side = within(await screen.findByRole("complementary"));
    for (const said of lines) expect(side.getByText(said)).toBeTruthy();
  });
});
