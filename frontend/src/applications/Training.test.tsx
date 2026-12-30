import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import App from "../App";
import type { Attempt, Round, Training, TrainingQuestion } from "../api";
import { aFormReview, aRound, aRow, applicationsRoutes, aTrainingQuestion, anAttempt, fakeApi, reviewRoutes, type Call } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const PATH = "/api/applications/4/rounds/1/training";
const SECOND = "Conduisez-vous un chariot ?";

beforeEach(() => localStorage.setItem("applai.toggle", "in_process"));
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const status = (code: number) => new Response(null, { status: code });
type Server = { questions: TrainingQuestion[]; state: "sent" | "refused"; replies: Record<string, (call: Call) => unknown> };

/** The app with one interviewed application, its round 1 and this training, as now holds it at each load;
 * replies: what a write answers, 202 else. */
function serve(questions: TrainingQuestion[], round: Partial<Round> = {}) {
  const now: Server = { questions, state: "sent", replies: {} };
  const board = () => applicationsRoutes({
    [now.state === "sent" ? "interviews" : "refused"]: [aRow({
      id: 4, title: "Agent de transit", state: now.state, interview_at: "2026-12-16T09:30:00Z", process: now.state === "sent" ? "to_schedule" : null,
      round_position: 1, round_count: 1, rounds: [aRound({ kind: "technical", person: "Alex Perrin", ...round })],
    })],
  })["GET /api/applications"];
  const training = (): Training => ({ questions: now.questions, next: now.questions.find((q) => !q.done)?.id ?? null });
  const writes = [
    "POST /questions", ...[11, 12].flatMap((id) => [`POST /questions/${id}/attempts`, `PUT /questions/${id}/mark`, `POST /questions/${id}/translation`]),
    ...[21, 22].map((id) => `POST /attempts/${id}/feedback`),
  ];
  const calls = fakeApi({
    ...reviewRoutes(), ...applicationsRoutes(), "GET /api/applications": board,
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state: "sent", title: "Agent de transit" }),
    [`GET ${PATH}`]: () => now.replies.load?.({ method: "GET", path: PATH, body: undefined }) ?? training(),
    ...Object.fromEntries(writes.map((write) => [write.replace(" ", ` ${PATH}`), (call: Call) => (now.replies[write] ?? (() => status(202)))(call)])),
  });
  return { now, sent: () => calls.filter((call) => call.path.startsWith(PATH) && call.method !== "GET") };
}

/** The training of round 1, opened from the Interviews tab. */
async function open() {
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: /^(Candidatures|Applications)$/ }));
  fireEvent.click(await screen.findByRole("button", { name: /^(Voir l’envoi|See what was sent)$/ }));
  const panel = await screen.findByRole("tabpanel");
  fireEvent.click(within(panel).getByRole("button", { name: /^(Entraînement|Training)$/ }));
  await within(panel).findByRole("button", { name: /^(Retour aux entretiens|Back to the interviews)$/ });
  await waitFor(() => expect(within(panel).queryByText(/^(Chargement…|Loading…)$/)).toBeNull());
  return panel;
}

const button = (panel: HTMLElement, name: string) => within(panel).getByRole<HTMLButtonElement>("button", { name });
const box = (panel: HTMLElement) => within(panel).getByRole<HTMLTextAreaElement>("textbox", { name: fr["training.your_answer"] });
const type = (panel: HTMLElement, value: string) => fireEvent.change(box(panel), { target: { value } });
const plain = (text: string | null) => (text ?? "").replace(/\s+/g, " "); // a no-break space reads as a space
const region = (within_: HTMLElement, name: string) => plain(within(within_).getByRole("region", { name }).textContent);
const pressed = (panel: HTMLElement) =>
  within(within(panel).getByRole("group", { name: fr["training.marks"] })).queryByRole("button", { pressed: true })?.textContent?.replace("✓ ", "");
const time = (panel: HTMLElement) => panel.querySelector("[data-time]")?.textContent;
const tried = (attempts: Attempt[], values: Partial<TrainingQuestion> = {}) => aTrainingQuestion({ done: true, attempts, ...values });
const other = aTrainingQuestion({ id: 12, text: SECOND });

it.each([["fr", fr], ["en", en]] as const)("asks one question, sends the answer and shows its feedback once written, in %s", async (language, w) => {
  localStorage.setItem("applai.language", language);
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { now, sent } = serve([aTrainingQuestion(), other]);
  const running = anAttempt({ feedback: null, running: true, error: "interrupted" });
  now.replies["POST /questions/11/attempts"] = () => {
    now.questions = [aTrainingQuestion({ attempts: [running] }), other];
    return status(202);
  };
  const panel = await open();

  expect(within(panel).getByText(w["training.position"].replace("{n}", "1").replace("{count}", "2"))).toBeTruthy();
  expect(region(panel, w["training.asks"].replace("{person}", "Alex Perrin"))).toContain("Racontez un retard évité.");
  expect(within(panel).queryByText(SECOND)).toBeNull();
  const answer = within(panel).getByRole("textbox", { name: w["training.your_answer"] });
  expect(button(panel, w["training.send"]).disabled).toBe(true);
  fireEvent.change(answer, { target: { value: `  ${running.answer} ` } });
  fireEvent.click(button(panel, w["training.send"]));

  expect(await within(panel).findByText(w["training.running"])).toBeTruthy();
  expect(within(panel).queryByRole("alert")).toBeNull(); // what a restart would leave
  expect(sent()).toEqual([{ method: "POST", path: `${PATH}/questions/11/attempts`, body: { answer: running.answer } }]);
  now.questions = [tried([anAttempt()]), other];
  await vi.advanceTimersByTimeAsync(2000);
  await waitFor(() => expect(region(panel, w["training.works"])).toContain("Vous partez d’un exemple."));
  const correct = region(panel, w["training.to_correct"]);
  const quote = plain(w["training.quoted"].replace("{text}", "tous les entrepôts d’Europe"));
  expect(correct).toContain(w["training.unproven.one"].replace("{quotes}", quote));
  expect(correct).toContain(`${w["training.fact_says"].replace("{fact}", "Retards de livraison réduits de 20 % en 2024.")} F2`);
  expect(correct).toContain("Donnez le point de départ");
  expect(region(panel, w["training.stronger"])).toContain("J’ai réduit les retards de 20 %. F2");
  // The feedback read, it still shows the question it is about, until the candidate goes on.
  fireEvent.click(button(panel, w["training.next"]));
  expect(within(panel).getByText(plain(w["training.quoted"].replace("{text}", SECOND)))).toBeTruthy();
});

it("says so when no fact answers the question, or several passages are in none, and shows no empty box", async () => {
  const feedback = { works: "C’est clair.", to_correct: [{ quotes: ["dix ans", "un diplôme"], facts: [] }], stronger: [], facts: {} };
  serve([tried([anAttempt({ feedback })])]);
  const panel = await open();

  expect(region(panel, fr["training.to_correct"])).toContain("« dix ans », « un diplôme » ne sont dans aucun de vos faits validés.");
  expect(region(panel, fr["training.stronger"])).toContain(fr["training.no_stronger"]);
  expect(within(panel).getByText(fr["training.over"])).toBeTruthy();
  cleanup();

  serve([tried([anAttempt({ feedback: { ...feedback, to_correct: [] } })])]);
  expect(within(await open()).queryByRole("region", { name: fr["training.to_correct"] })).toBeNull();
});

const words = (n: number) => Array.from({ length: n }, () => "mot").join(" ");
it.each([
  ["", ""],
  [" \n : ? « » ", ""],
  ["Oui", "5 secondes environ à l’oral"],
  ["Chez Brindille Logistique, j’ai construit une prévision des délais de livraison. Je comparais la prévision au délai réel, et elle a servi à tous les entrepôts d’Europe.", "15 secondes environ à l’oral"],
  [words(120), "1 min environ à l’oral"],
  [words(150), "1 min 15 s environ à l’oral"],
])("shows about how long an answer takes to say, from its words: %#", async (answer, said) => {
  serve([aTrainingQuestion()]);
  const panel = await open();
  type(panel, answer);

  expect(time(panel)).toBe(said);
});

it("starts at the question to go on with, and moves to any other", async () => {
  serve([tried([anAttempt()]), other]);
  const panel = await open();

  expect(within(panel).getByText(`« ${SECOND} »`)).toBeTruthy();
  expect(Array.from(panel.querySelectorAll("[data-done]")).map((s) => s.getAttribute("data-done"))).toEqual(["true", "false"]);
  type(panel, "Oui, depuis 2024.");
  fireEvent.click(button(panel, "Question 1"));
  expect(region(panel, fr["training.works"])).toContain("exemple");
  fireEvent.click(button(panel, "Question 2"));
  expect(box(panel).value).toBe("Oui, depuis 2024."); // what was typed stays with its question
});

it.each([
  ["a timeout", "timeout", fr["message.timeout"]],
  ["a restart", "interrupted", fr["message.interrupted"]],
  ["a refusal by code", "training_feedback_refused: a sentence cites #F5, whose diffusion is never", fr["message.training_feedback_refused"]],
  ["the demo", "no_recording", fr["message.no_recording"]],
  ["a profile refused", "profile.yaml: profile refused", "profile.yaml: profile refused"],
])("keeps the answer when its feedback failed, says why, and asks again for the same attempt: %s", async (_, error, said) => {
  const failed = anAttempt({ feedback: null, error });
  const { now, sent } = serve([aTrainingQuestion({ attempts: [failed] })]);
  now.replies["POST /attempts/21/feedback"] = () => {
    now.questions = [tried([anAttempt()])];
    return status(202);
  };
  const panel = await open();

  expect(within(panel).getByRole("alert").textContent).toBe(fr["training.failed"].replace("{error}", said));
  expect(within(panel).getByText(failed.answer)).toBeTruthy();
  fireEvent.click(button(panel, fr["training.ask_again"]));

  await waitFor(() => expect(region(panel, fr["training.works"])).toContain("exemple"));
  expect(sent().map((call) => call.path)).toEqual([`${PATH}/attempts/21/feedback`]);
  expect(within(panel).queryByRole("alert")).toBeNull();
});

it.each([
  ["the server failed", () => status(500), fr["training.problem.failed"]],
  ["it cannot be reached", () => Promise.reject(new TypeError("down")), fr["training.problem.failed"]],
  ["the agents are off", () => status(503), fr["training.problem.off"]],
  ["the application is refused", () => status(409), fr["training.problem.refused"]],
])("keeps what was typed when an answer is not sent: %s", async (_, reply, said) => {
  const { now, sent } = serve([aTrainingQuestion()]);
  now.replies["POST /questions/11/attempts"] = reply;
  const panel = await open();
  type(panel, "Une réponse.");
  fireEvent.click(button(panel, fr["training.send"]));

  expect(await within(panel).findByText(said)).toBeTruthy();
  expect(box(panel).value).toBe("Une réponse.");
  now.replies = {};
  await waitFor(() => expect(button(panel, fr["training.send"]).disabled).toBe(false));
  fireEvent.click(button(panel, fr["training.send"]));
  await waitFor(() => expect(within(panel).queryByText(said)).toBeNull());
  expect(sent()).toHaveLength(2);
});

it("shows an answer stored though its reply was lost as sent: another click makes no second attempt", async () => {
  const { now, sent } = serve([aTrainingQuestion()]);
  now.replies["POST /questions/11/attempts"] = () => {
    now.questions = [aTrainingQuestion({ attempts: [anAttempt({ answer: "Une réponse.", feedback: null, running: true })] })];
    throw new TypeError("lost");
  };
  const panel = await open();
  type(panel, "Une réponse.");
  fireEvent.click(button(panel, fr["training.send"]));

  expect(await within(panel).findByText(fr["training.running"])).toBeTruthy();
  expect(within(panel).queryByRole("alert")).toBeNull();
  expect(within(panel).queryByRole("button", { name: fr["training.send"] })).toBeNull();
  expect(sent()).toHaveLength(1);
});

it("says a training did not load, or that its round was deleted", async () => {
  const { now } = serve([aTrainingQuestion()]);
  now.replies.load = () => status(500);
  const panel = await open();
  expect(within(panel).getByRole("alert").textContent).toBe(fr["training.unread"]);
  now.replies.load = () => status(404);
  fireEvent.click(button(panel, fr["training.unread.retry"]));

  expect(await within(panel).findByText(fr["training.problem.gone"])).toBeTruthy();
  expect(within(panel).queryByRole("button", { name: fr["training.unread.retry"] })).toBeNull();
});

it("tries again with a new attempt, and compares the last one with an earlier one, side by side", async () => {
  const first = anAttempt({ answer: "Le premier." });
  const stronger = [{ text: "J’ai réduit les retards.", facts: ["F2"] }, { text: "Je les mesurais.", facts: ["F2"] }];
  const second = anAttempt({ id: 22, answer: "Le second.", feedback: { ...anAttempt().feedback!, works: "Plus précis.", stronger } });
  const { sent } = serve([tried([first])]);
  const alone = await open();
  expect(within(alone).queryByRole("button", { name: /Comparer/ })).toBeNull();
  fireEvent.click(button(alone, fr["training.again"]));
  expect(within(alone).getByRole("region", { name: "Votre réponse · Essai 2" })).toBeTruthy();
  expect(box(alone).value).toBe("");
  fireEvent.click(button(alone, "Voir l’essai 1"));
  expect(within(alone).getByText("Le premier.")).toBeTruthy();
  cleanup();

  serve([tried([first, second])]);
  const panel = await open();
  expect(within(panel).queryByText("Le premier.")).toBeNull();
  fireEvent.click(button(panel, "Comparer · Essai 1"));

  const [left, right] = Array.from(panel.querySelectorAll<HTMLElement>("[data-attempt]"));
  expect(left?.textContent).toMatch(/Essai 1.*Le premier\..*Vous partez d’un exemple\./);
  expect(right?.textContent).toMatch(/Essai 2.*Le second\..*Plus précis\./);
  expect(right?.textContent).toMatch(/J’ai réduit les retards\. F2 Je les mesurais\. F2$/); // each sentence keeps its own facts
  expect(left?.parentElement).toBe(right?.parentElement);
  expect(left?.parentElement?.className).toContain("@sm:grid-cols-2");
  fireEvent.click(button(panel, "Ne plus comparer · Essai 1"));
  expect(panel.querySelectorAll("[data-attempt]")).toHaveLength(1);
  expect(sent()).toEqual([]);
});

it("asks a hard question of another round anew, its earlier attempt at hand", async () => {
  serve([aTrainingQuestion({ origin: "other_round", mark: "to_work_on", attempts: [anAttempt({ here: false, feedback: null, error: "timeout" })] })]);
  const panel = await open();

  expect(within(panel).getByText(fr["training.origin.other_round"])).toBeTruthy();
  expect(pressed(panel)).toBe("À travailler");
  expect(box(panel).value).toBe("");
  fireEvent.click(button(panel, "Voir l’essai 1"));
  // made for another round: tried again here, never written again there
  expect(within(panel).queryByRole("button", { name: fr["training.ask_again"] })).toBeNull();
  expect(button(panel, fr["training.again"])).toBeTruthy();
});

it("marks a question ready or to work on, and takes the mark back", async () => {
  const { now, sent } = serve([aTrainingQuestion()]);
  now.replies["PUT /questions/11/mark"] = ({ body }) => {
    now.questions = [aTrainingQuestion(body as Partial<TrainingQuestion>)];
    return status(204);
  };
  const panel = await open();
  for (const [name, after] of [["Prête", "Prête"], ["À travailler", "À travailler"], ["À travailler", undefined]] as const) {
    fireEvent.click(button(panel, name));
    await waitFor(() => expect([pressed(panel), button(panel, name).disabled]).toEqual([after, false]));
  }

  expect(sent().map((call) => call.body)).toEqual([{ mark: "ready" }, { mark: "to_work_on" }, { mark: null }]);
});

it("asks in the other language, translated once, the original staying until then", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { now, sent } = serve([aTrainingQuestion()]);
  now.replies["POST /questions/11/translation"] = () => {
    now.questions = [aTrainingQuestion({ translating: true })];
    return status(202);
  };
  const panel = await open();
  fireEvent.click(button(panel, "English"));

  expect(await within(panel).findByText(fr["training.translating"])).toBeTruthy();
  expect(within(panel).getByText("« Racontez un retard évité. »").lang).toBe("fr");
  now.questions = [aTrainingQuestion({ translation: "Tell me about a delay you avoided." })];
  await vi.advanceTimersByTimeAsync(2000);
  expect((await within(panel).findByText("« Tell me about a delay you avoided. »")).lang).toBe("en");
  fireEvent.click(button(panel, "Français"));
  expect(within(panel).getByText("« Racontez un retard évité. »")).toBeTruthy();
  expect(sent()).toHaveLength(1);
});

it.each([
  ["the run failed", () => status(202), { translation_error: "overloaded" }, fr["training.untranslated"].replace("{error}", fr["message.overloaded"])],
  ["the ask failed", () => status(500), {}, null],
])("says a question is not translated and asks again on a click only: %s", async (_, reply, values, said) => {
  const { now, sent } = serve([aTrainingQuestion()]);
  now.replies["POST /questions/11/translation"] = () => {
    now.questions = [aTrainingQuestion(values)];
    return reply();
  };
  const panel = await open();
  fireEvent.click(button(panel, "English"));

  const again = await within(panel).findByRole("button", { name: fr["training.translate"] });
  expect(within(panel).queryByRole("alert")?.textContent ?? null).toBe(said);
  expect(sent()).toHaveLength(1);
  now.replies["POST /questions/11/translation"] = () => {
    now.questions = [aTrainingQuestion({ translation: "Tell me." })];
    return status(202);
  };
  fireEvent.click(again);
  expect(await within(panel).findByText("« Tell me. »")).toBeTruthy();
  expect(sent()).toHaveLength(2);
});

it("adds a question in the language chosen, also where the round has no prep sheet", async () => {
  const { now, sent } = serve([]);
  now.replies["POST /questions"] = () => {
    now.questions = [aTrainingQuestion({ origin: "added", text: "Pourquoi partir ?" })];
    return status(204);
  };
  const panel = await open();
  expect(within(panel).getByText(fr["training.none"])).toBeTruthy();
  fireEvent.click(button(panel, fr["training.add"]));
  fireEvent.change(within(panel).getByLabelText(fr["training.add.label"]), { target: { value: " Pourquoi partir ? " } });
  fireEvent.click(button(panel, fr["training.add"]));

  expect(await within(panel).findByText("« Pourquoi partir ? »")).toBeTruthy();
  expect(within(panel).getByText(fr["training.origin.added"])).toBeTruthy();
  expect(sent().map((call) => call.body)).toEqual([{ text: "Pourquoi partir ?", language: "fr" }]);
});

it("finds the demo's answer typed, ready to send", async () => {
  serve([aTrainingQuestion({ suggested: "Une réponse enregistrée." })]);
  const panel = await open();

  expect(box(panel).value).toBe("Une réponse enregistrée.");
  expect(button(panel, fr["training.send"]).disabled).toBe(false);
});

it("goes back to the rounds, the focus on the button that opened it; Escape never loses an answer", async () => {
  serve([aTrainingQuestion()]);
  const panel = await open();
  expect(within(panel).queryByRole("button", { name: fr["rounds.add"] })).toBeNull();
  type(panel, "Une réponse.");
  fireEvent.keyDown(box(panel), { key: "Escape" });
  expect(box(panel).value).toBe("Une réponse.");
  type(panel, "");
  fireEvent.keyDown(box(panel), { key: "Escape" });

  expect(document.activeElement).toBe(button(panel, fr["training.title"]));
  expect(button(panel, fr["rounds.add"])).toBeTruthy();
});

it.each([
  ["Back", (panel: HTMLElement) => fireEvent.click(button(panel, fr["training.back"]))],
  ["Escape", (panel: HTMLElement) => fireEvent.keyDown(box(panel), { key: "Escape" })],
])("keeps the answers typed at each question when %s closes the training", async (_, leave) => {
  serve([tried([anAttempt()]), other]);
  const panel = await open();
  type(panel, "Oui, depuis 2024.");
  fireEvent.click(button(panel, "Question 1"));
  fireEvent.click(button(panel, fr["training.again"]));
  type(panel, "Un essai en cours.");
  fireEvent.click(button(panel, "Question 2"));
  type(panel, "");
  leave(panel);

  fireEvent.click(button(panel, fr["training.title"]));
  fireEvent.click(await within(panel).findByRole("button", { name: "Question 1" }));
  expect(box(panel).value).toBe("Un essai en cours.");
});

it("offers to ask again for each of two questions whose translation was refused", async () => {
  const { now, sent } = serve([aTrainingQuestion(), other]);
  now.replies["POST /questions/11/translation"] = () => status(500);
  now.replies["POST /questions/12/translation"] = () => status(500);
  const panel = await open();
  fireEvent.click(button(panel, "English"));
  await within(panel).findByRole("button", { name: fr["training.translate"] });
  fireEvent.click(button(panel, "Question 2"));
  await within(panel).findByRole("button", { name: fr["training.translate"] });
  fireEvent.click(button(panel, "Question 1"));

  expect(button(panel, fr["training.translate"])).toBeTruthy();
  expect(within(panel).queryByText(fr["training.translating"])).toBeNull();
  expect(sent()).toHaveLength(2);
});

it("reads a mark stored though its reply was lost as set: no second click takes it back", async () => {
  const { now, sent } = serve([aTrainingQuestion()]);
  now.replies["PUT /questions/11/mark"] = () => {
    now.questions = [aTrainingQuestion({ mark: "ready" })];
    throw new TypeError("lost");
  };
  const panel = await open();
  fireEvent.click(button(panel, "Prête"));

  await waitFor(() => expect([pressed(panel), button(panel, "Prête").disabled]).toEqual(["Prête", false]));
  expect(within(panel).queryByRole("alert")).toBeNull();
  expect(sent()).toHaveLength(1);
});

it.each([
  ["running", anAttempt({ feedback: null, running: true, error: "interrupted" })],
  ["written", anAttempt()],
])("reads a feedback asked again as asked though its reply was lost: %s", async (_, after) => {
  const { now, sent } = serve([aTrainingQuestion({ attempts: [anAttempt({ feedback: null, error: "timeout" })] })]);
  now.replies["POST /attempts/21/feedback"] = () => {
    now.questions = [aTrainingQuestion({ attempts: [after] })];
    throw new TypeError("lost");
  };
  const panel = await open();
  fireEvent.click(button(panel, fr["training.ask_again"]));

  await waitFor(() => expect(within(panel).queryByRole("button", { name: fr["training.ask_again"] })).toBeNull());
  await waitFor(() => expect(button(panel, "Prête").disabled).toBe(false));
  expect(within(panel).queryByRole("alert")).toBeNull();
  expect(sent()).toHaveLength(1);
});

it.each([
  ["done", { status: "done" }, "sent", 1],
  ["cancelled", { status: "cancelled", position: null }, "sent", 0],
  ["of a refused application", {}, "refused", 0],
] as const)("offers the training on a round %s only where it can be saved", async (_, round, state, count) => {
  if (state === "refused") localStorage.setItem("applai.toggle", "ended");
  serve([], round).now.state = state;
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: "Candidatures" }));
  fireEvent.click(await screen.findByRole("button", { name: "Voir l’envoi" }));

  const panel = await screen.findByRole("tabpanel");
  expect(within(panel).queryAllByRole("button", { name: fr["training.title"] })).toHaveLength(count);
});
