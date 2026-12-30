import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import App from "../App";
import type { Round } from "../api";
import { aFormReview, aPrepSheet, aRound, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const ASK = "POST /api/applications/4/rounds/1/prep-sheet";

beforeEach(() => localStorage.setItem("applai.toggle", "in_process"));
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** The Interviews tab of a sent application with this one round, as now holds it at each load. */
async function openTab(round: Partial<Round>, { ask = () => new Response(null, { status: 202 }) as unknown, state = "sent" } = {}) {
  const now = { round: aRound({ kind: "technical", ...round }) };
  const board = () => {
    const row = aRow({
      id: 4, title: "Agent de transit", state, interview_at: "2026-12-16T09:30:00Z", process: state === "sent" ? "to_schedule" : null,
      round_position: 1, round_count: 1, rounds: [now.round], running: now.round.preparing ? "prep_sheet" : null,
    });
    return applicationsRoutes({ [state === "sent" ? "interviews" : "refused"]: [row] })["GET /api/applications"];
  };
  const calls = fakeApi({
    ...reviewRoutes(), ...applicationsRoutes(), "GET /api/applications": board, [ASK]: () => ask(),
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state, title: "Agent de transit" }),
  });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: /^(Candidatures|Applications)$/ }));
  fireEvent.click(await screen.findByRole("button", { name: /^(Voir l’envoi|See what was sent)$/ }));
  const panel = await screen.findByRole("tabpanel");
  return { now, panel, asked: () => calls.filter((call) => call.method === "POST").length };
}

const again = (panel: HTMLElement) => within(panel).queryByRole<HTMLButtonElement>("button", { name: fr["prep_sheet.again"] });
const section = (panel: HTMLElement, name: string) => within(panel).getByRole("region", { name }).textContent;

it.each([["fr", fr], ["en", en]] as const)("shows a round's sheet: its strengths with their facts, its gaps as gaps, in %s", async (language, words) => {
  localStorage.setItem("applai.language", language);
  const sheet = aPrepSheet();
  const { panel } = await openTab({ prep_sheet: sheet });

  expect(within(panel).getByText(words["prep_sheet.title"])).toBeTruthy();
  expect(section(panel, words["prep_sheet.checks"])).toContain(sheet.checks);
  expect(section(panel, words["prep_sheet.strengths"])).toMatch(/Gestion d’un quai.*J’ai réduit les retards de 20 %\..*F2/);
  const gaps = section(panel, words["prep_sheet.gaps"]);
  expect(gaps).toContain(`Permis cariste${words["prep_sheet.gap"]}`);
  // the fact to confirm is said to be one, beside the gap, and is no strength
  expect(gaps).toContain(`Encadrement${words["prep_sheet.gap_to_confirm"].replace("{fact}", "Encadre trois caristes.")}`);
  expect(section(panel, words["prep_sheet.strengths"])).not.toContain("Encadre");
  expect(section(panel, words["prep_sheet.questions"])).toMatch(/Racontez un retard évité\..*F2.*Conduisez-vous un chariot \?$/);
  expect(section(panel, words["prep_sheet.to_ask"])).toContain("Combien de camions par jour ?");
  expect(within(panel).getAllByText("F2")[0]?.title).toBe(sheet.facts.F2);
  expect(within(panel).getByRole("button", { name: words["prep_sheet.again"] })).toBeTruthy();
  expect(within(panel).queryByText(/autre type|another type/)).toBeNull();
});

it("sets strengths beside gaps, a sentence's facts after it, and a question's at the right of its row", async () => {
  const { panel } = await openTab({ prep_sheet: aPrepSheet() });
  const region = (name: string) => within(panel).getByRole("region", { name });

  expect(region(fr["prep_sheet.strengths"]).parentElement).toBe(region(fr["prep_sheet.gaps"]).parentElement);
  // @sm is 384 px: the sheet has 438 px in the panel, less than @md (448 px)
  expect(region(fr["prep_sheet.strengths"]).parentElement?.className).toMatch(/(^| )@sm:grid-cols-2/);
  const sentence = within(region(fr["prep_sheet.strengths"])).getByText("F2").closest("p");
  expect(sentence?.textContent).toBe("J’ai réduit les retards de 20 %. F2");
  expect(sentence?.className).not.toContain("flex");
  const asked = within(region(fr["prep_sheet.questions"])).getByText("F2").closest("[data-question]");
  expect(asked?.textContent).toBe("Racontez un retard évité.F2");
  expect(asked?.className).toContain("justify-between");
});

it.each([["fr", "1 question", "2 questions"], ["en", "1 question", "2 questions"]])("counts the likely questions, in %s", async (language, one, two) => {
  localStorage.setItem("applai.language", language);
  const { panel } = await openTab({ prep_sheet: aPrepSheet() });
  expect(within(panel).getByText(two)).toBeTruthy();
  cleanup();

  const single = await openTab({ prep_sheet: aPrepSheet({ questions: aPrepSheet().questions.slice(0, 1) }) });
  expect(within(single.panel).getByText(one)).toBeTruthy();
});

it("says a sheet was written for another type of round once the type changed", async () => {
  const { panel } = await openTab({ kind: "final", prep_sheet: aPrepSheet() });

  expect(within(panel).getByText("Écrite pour une étape d’un autre type : Entretien technique.")).toBeTruthy();
});

it("shows no empty box when the offer has no gap, or nothing matched", async () => {
  const [strength, gap] = aPrepSheet().requirements;
  const { panel } = await openTab({ prep_sheet: aPrepSheet({ requirements: strength ? [strength] : [] }) });
  expect(within(panel).queryByRole("region", { name: fr["prep_sheet.gaps"] })).toBeNull();
  cleanup();

  const other = await openTab({ prep_sheet: aPrepSheet({ requirements: gap ? [gap] : [] }) });
  expect(within(other.panel).queryByRole("region", { name: fr["prep_sheet.strengths"] })).toBeNull();
});

it("follows a sheet asked for again: the old one stays, with no second ask, until the new one is there", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { now, panel, asked } = await openTab({ prep_sheet: aPrepSheet() }, {
    ask: () => {
      now.round = { ...now.round, preparing: true };
      return new Response(null, { status: 202 });
    },
  });

  fireEvent.click(again(panel) as HTMLElement);

  expect(await within(panel).findByText(fr["prep_sheet.preparing"])).toBeTruthy();
  expect(again(panel)).toBeNull();
  expect(section(panel, fr["prep_sheet.checks"])).toContain("organiser un quai");
  now.round = { ...now.round, preparing: false, prep_sheet: aPrepSheet({ checks: "Votre sens des priorités." }) };
  await vi.advanceTimersByTimeAsync(4000); // the board loads by itself while a sheet is prepared
  await waitFor(() => expect(section(panel, fr["prep_sheet.checks"])).toContain("sens des priorités"));
  expect(within(panel).queryByText(fr["prep_sheet.preparing"])).toBeNull();
  expect(asked()).toBe(1);
});

it("loads the board by itself too while a sheet waits for its run to start", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { now, panel } = await openTab({ preparing: true, prep_error: "interrupted" }); // what a restart would leave
  expect(within(panel).queryByRole("alert")).toBeNull();
  expect(within(panel).getByText(fr["prep_sheet.preparing"])).toBeTruthy();
  now.round = { ...now.round, preparing: false, prep_error: null, prep_sheet: aPrepSheet() };

  await vi.advanceTimersByTimeAsync(4000);

  await waitFor(() => expect(within(panel).getByText(fr["prep_sheet.title"])).toBeTruthy());
});

const no = (error: string) => fr["prep_sheet.failed"].replace("{error}", error);
it.each([
  ["never prepared", null, fr["prep_sheet.none"]],
  ["lost to a restart", "interrupted", no(fr["message.interrupted"])],
  ["too long", "timeout", no(fr["message.timeout"])],
  ["refused", "prep_sheet_refused: a sentence cites #F5, whose diffusion is never", no(fr["message.prep_sheet_refused"])],
  ["an offer with no text", "prep_sheet_no_description", no(fr["message.prep_sheet_no_description"])],
  ["the demo", "no_recording", no("la démo n’a pas d’enregistrement pour cette demande")],
  ["a profile refused", "profile.yaml: profile refused", no("profile.yaml: profile refused")],
])("never reads as an empty sheet, and can be asked again: %s", async (_, prep_error, said) => {
  const { panel, asked } = await openTab({ prep_error });

  expect(within(panel).getByText(said)).toBeTruthy();
  expect(within(panel).queryByText(fr["prep_sheet.title"])).toBeNull();
  fireEvent.click(again(panel) as HTMLElement);
  await waitFor(() => expect(asked()).toBe(1));
});

it("says a newer sheet failed above the one that stays", async () => {
  const { panel } = await openTab({ prep_error: "timeout", prep_sheet: aPrepSheet() });

  expect(within(panel).getByRole("alert").textContent).toBe(fr["prep_sheet.failed_again"].replace("{error}", fr["message.timeout"]));
  expect(section(panel, fr["prep_sheet.checks"])).toContain("organiser un quai");
});

it("says so when the ask itself fails, and the next click asks again", async () => {
  const { panel, asked } = await openTab({}, { ask: () => new Response("boom", { status: 500 }) });

  fireEvent.click(again(panel) as HTMLElement);

  expect(await within(panel).findByText(fr["prep_sheet.not_asked"])).toBeTruthy();
  fireEvent.click(again(panel) as HTMLElement);
  await waitFor(() => expect(asked()).toBe(2));
});

it.each([
  ["done", { status: "done" }, "sent"],
  ["cancelled", { status: "cancelled", position: null }, "sent"],
  ["of a refused application", {}, "refused"],
] as const)("asks for none for a round %s, whose earlier failure no longer matters; a sheet it has stays", async (_, values, state) => {
  if (state === "refused") localStorage.setItem("applai.toggle", "ended");
  const { now, panel } = await openTab({ ...values, prep_error: "interrupted" }, { state });
  expect(again(panel)).toBeNull();
  expect(panel.textContent).not.toMatch(/fiche/i);
  cleanup();

  const sheet = await openTab({ ...now.round, prep_sheet: aPrepSheet() }, { state });
  expect(section(sheet.panel, fr["prep_sheet.checks"])).toContain("organiser un quai");
  expect(again(sheet.panel)).toBeNull();
});
