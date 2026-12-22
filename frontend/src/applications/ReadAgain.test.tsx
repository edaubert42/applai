import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const boardOf = (...rows: ReturnType<typeof aRow>[]) => applicationsRoutes({ in_progress: rows })["GET /api/applications"];
const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);
const posts = (calls: { method: string; path: string }[]) => calls.filter((call) => call.method === "POST").map((call) => call.path);
const READ = ["drafted", "answers_checked", "filled", "reviewed"];
const PATH = "/api/applications/1/read-again";

async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
  const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
  if (language === "en") localStorage.setItem("applai.language", "en");
  render(<App />);
  const words = language === "en" ? en : fr;
  fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
  await screen.findAllByRole("region");
  return calls;
}

const button = (name: string) => screen.getByRole("button", { name });
const ask = () => fireEvent.click(button(fr["applications.read_again.open"]));
const yes = () => fireEvent.click(button(fr["applications.read_again.confirm"]));

describe("reading a form again", () => {
  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("is in the menu of an application drafted to reviewed only, in %s", async (language, words) => {
    const offered = READ.map((state) => ({ title: `Poste ${state}`, state }));
    const others = [
      ...["created", "form_captured", "form_checked", "validated", "sent", "refused", "dropped"].map((state) => ({ title: `Poste ${state}`, state })),
      { title: "Copilote", copilot_at: "2026-11-20T09:00:00Z" },
      { title: "À la main", by_hand_at: "2026-11-20T09:00:00Z" },
      { title: "Occupée", running: "cv_tailoring" },
      { title: "Ancienne", id: null, state: "drafted" },
    ];
    const rows = [...offered, ...others].map((row, i) => aRow({ id: i + 1, offer_id: i + 1, lists_without_choices: 1, ...row }));
    await openBoard(applicationsRoutes({ in_progress: rows }), language);

    const name = words["applications.read_again.open"];
    const line = words["applications.read_again.lists.one"];
    for (const { title } of offered) {
      expect(rowOf(title).getByRole("button", { name }).closest("details")).toBeTruthy();
      expect(rowOf(title).getByText(line)).toBeTruthy();
    }
    for (const { title } of others) {
      expect(rowOf(title).queryByRole("button", { name })).toBeNull();
      expect(rowOf(title).queryByText(line)).toBeNull();
    }
  });

  it("asks first, starts nothing on a no, and sends one request on two quick yeses", async () => {
    let board = boardOf(aRow({ state: "reviewed" }));
    const calls = await openBoard({
      "GET /api/applications": () => board,
      [`POST ${PATH}`]: () => {
        board = boardOf(aRow({ state: "reviewed", running: "form_reader", cause: { code: "step_failed", count: null } }));
        return new Response(null, { status: 202 });
      },
    });

    ask();
    const labels = [fr["applications.read_again.open"], fr["applications.read_again.confirm"], fr["decline.cancel"]];
    expect(labels).toEqual(["Relire le formulaire", "Oui, relire", "Annuler"]);
    expect(fr["applications.read_again.question"]).toBe(
      "Les réponses déjà validées sont gardées quand leur question ne change pas. Le formulaire sera rempli de nouveau.",
    );
    expect(screen.getByText(fr["applications.read_again.question"])).toBeTruthy();
    fireEvent.click(button(fr["decline.cancel"]));
    expect(screen.queryByText(fr["applications.read_again.question"])).toBeNull();
    expect(posts(calls)).toEqual([]);

    ask();
    const confirm = button(fr["applications.read_again.confirm"]);
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    // While it runs the card says so, as for a first read, whatever else blocks it.
    expect(await screen.findByText(fr["applications.running.form_reader"])).toBeTruthy();
    expect(screen.queryByText(fr["applications.read_again.question"])).toBeNull();
    expect(posts(calls)).toEqual([PATH]);
  });

  it("loads the board again on a 409, and says another failure under the question, which stays", async () => {
    let status = 500;
    let board = boardOf(aRow());
    const calls = await openBoard({
      "GET /api/applications": () => board,
      [`POST ${PATH}`]: () => {
        if (status === 409) board = boardOf(aRow({ state: "form_checked" }));
        return new Response("{}", { status });
      },
    });

    ask();
    yes();
    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.read_again.failed"]);
    expect(screen.getByText(fr["applications.read_again.question"])).toBeTruthy();

    status = 409;
    yes();
    expect(await screen.findByText(fr["applications.state.form_checked"])).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(posts(calls)).toEqual([PATH, PATH]);
  });

  it.each(READ)("says why a read failed on a %s card and offers it again; a new read clears it", async (state) => {
    const reason = "La page de l’offre renvoie une erreur";
    const failed = aRow({ state, form_agent_error: "form_agent_failed", form_agent_reason: reason });
    let board = boardOf(failed);
    await openBoard({
      "GET /api/applications": () => board,
      [`POST ${PATH}`]: () => {
        board = boardOf({ ...failed, form_agent_error: null, form_agent_reason: null, running: "form_reader" });
        return new Response(null, { status: 202 });
      },
    });

    expect(screen.getByRole("alert").textContent).toBe(reason);
    ask();
    yes();
    await waitFor(() => expect(screen.queryByText(reason)).toBeNull());
  });

  it.each([
    ["form_agent_timeout", "message.form_agent_timeout"],
    ["form_agent_unreadable", "message.form_agent_unreadable"],
    ["form_agent_failed", "applications.read_again.read_failed"], // no address to paste past the first read
  ] as const)("words a read that failed with no sentence, %s", async (code, key) => {
    await openBoard(applicationsRoutes({ in_progress: [aRow({ state: "filled", form_agent_error: code })] }), "en");

    expect(screen.getByRole("alert").textContent).toBe(en[key]);
  });

  it.each([
    ["fr", fr, "Une liste obligatoire a été lue sans ses choix : relisez le formulaire.", "3 listes obligatoires ont été lues sans leurs choix : relisez le formulaire."],
    ["en", en, "A required list was read without its choices: read the form again.", "3 required lists were read without their choices: read the form again."],
  ] as const)("offers it on the card for lists read without choices, in %s", async (language, _, one, several) => {
    const rows = [1, 3, 0].map((n, i) => aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${n}`, lists_without_choices: n }));
    await openBoard(applicationsRoutes({ in_progress: rows }), language);

    expect(rowOf("Poste 1").getByRole("note").textContent).toBe(one);
    expect(rowOf("Poste 3").getByRole("note").textContent).toBe(several);
    expect(rowOf("Poste 0").queryByRole("note")).toBeNull();
  });
});
