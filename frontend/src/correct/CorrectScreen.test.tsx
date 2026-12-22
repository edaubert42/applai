import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Answer, Draft } from "../api";
import { aCvChange, aDraft, aRow, anAnswer, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const DRAFT = "GET /api/applications/1/draft";
const decision = (answer: number) => `POST /api/applications/1/draft/${answer}`;
const CHECKED = "POST /api/applications/1/answers-checked";

const second = anAnswer({
  id: 2,
  kind: "cover_letter",
  field_index: 1,
  label: "Lettre de motivation",
  sentences: [{ text: "Votre quai m’intéresse.", facts: [{ id: "#F9", text: "Quai de Brindille visité en 2025." }] }],
  text: "Votre quai m’intéresse.",
});

type Language = "fr" | "en";
const wordsOf = (language: Language) => (language === "en" ? en : fr);

/** Opens the Applications dashboard with one drafted row, then its Correct screen. */
async function openCorrect(
  routes: Record<string, unknown> = {},
  language: Language = "fr",
  draft: Draft = aDraft([anAnswer(), second]),
) {
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes({ waiting: [aRow()] }),
    [DRAFT]: draft,
    ...routes,
  });
  if (language === "en") localStorage.setItem("applai.language", "en");
  render(<App />);
  const words = wordsOf(language);
  fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
  fireEvent.click(await screen.findByRole("button", { name: words["correct.open"] }));
  await screen.findByRole("heading", { name: "Chef de quai" });
  return { calls, words };
}

const answerNamed = (name: string) => within(screen.getByRole("article", { name }));

describe("the entry point on the Applications dashboard", () => {
  it("gives only a drafted row a Correct button", async () => {
    fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({
        waiting: [aRow(), aRow({ id: 2, offer_id: 2, title: "Analyste", state: "form_checked" })],
      }),
    });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await screen.findAllByRole("region");

    expect(screen.getAllByRole("button", { name: fr["correct.open"] })).toHaveLength(1);
  });

  it("goes back to the dashboard with the Back button", async () => {
    const { words } = await openCorrect();

    fireEvent.click(screen.getByRole("button", { name: words["correct.back"] }));

    expect(await screen.findAllByRole("region")).not.toHaveLength(0);
    expect(screen.queryByRole("heading", { name: "Chef de quai", level: 2 })).toBeNull();
  });
});

describe("the Correct screen", () => {
  it.each(["fr", "en"] as const)(
    "shows the offer, each question, its text, its cited facts and its judge warning, in %s",
    async (language) => {
      const warned = anAnswer({ warnings: ["La phrase « 20 % » n’est pas soutenue par le fait cité."] });
      const { words } = await openCorrect({}, language, aDraft([warned, second]));

      expect(screen.getByRole("heading", { name: "Chef de quai" })).toBeTruthy();
      expect(screen.getByText("Brindille Logistique")).toBeTruthy();
      expect(screen.getByRole("link", { name: words["applications.offer"] }).getAttribute("href")).toBe(
        "https://jobs.example.org/brindille-logistique/chef-de-quai",
      );
      const question = answerNamed("Pourquoi ce poste ?");
      expect(question.getByText(/J’ai organisé les quais/)).toBeTruthy();
      expect(question.getByText("#F1")).toBeTruthy();
      expect(question.getByText("Responsable de quai chez Silo Nord, équipe de 40 personnes.")).toBeTruthy();
      expect(question.getByText("#F2")).toBeTruthy();
      expect(question.getByText(words["correct.status.pending"])).toBeTruthy();
      expect(question.getByRole("note").textContent).toContain("n’est pas soutenue par le fait cité");
      const letter = answerNamed("Lettre de motivation");
      expect(letter.getByText("#F9")).toBeTruthy();
      expect(letter.queryByRole("note")).toBeNull();
    },
  );

  it("shows every warning of an answer in its own card, and none on an answer without any", async () => {
    const flagged = anAnswer({
      warnings: ["judge_sentence:1 — F1 says a team of 40, not a warehouse of 40.", "judge_unsupported:2"],
    });
    const unchecked = { ...second, warnings: ["not_judged", "judge_answer:company_not_named"] };
    const clean = anAnswer({ id: 3, field_index: 2, label: "Disponibilité ?", warnings: [] });
    const short = anAnswer({ id: 4, field_index: 3, label: "Poste actuel", warnings: ["judge_answer:short_value"] });
    await openCorrect({}, "fr", aDraft([flagged, unchecked, clean, short]));

    const notes = (name: string) => answerNamed(name).queryAllByRole("note").map((note) => note.textContent);
    expect(notes("Pourquoi ce poste ?")).toEqual([
      "À vérifier : phrase 1 — F1 says a team of 40, not a warehouse of 40.",
      `À vérifier : ${fr["message.judge_unsupported"].replace("{detail}", "2")}`,
    ]);
    expect(notes("Lettre de motivation")).toEqual([
      `À vérifier : ${fr["message.not_judged"]}`,
      "À vérifier : la lettre ou le message ne nomme pas l’entreprise.",
    ]);
    expect(notes("Poste actuel")).toEqual(["À vérifier : un champ court attend une valeur, pas une phrase."]);
    expect(notes("Disponibilité ?")).toEqual([]);
  });

  it.each(["fr", "en"] as const)("marks an answer copied from a base answer, with no fact, editable, in %s", async (language) => {
    const salary = anAnswer({
      label: "Prétentions salariales",
      sentences: [],
      text: "Entre 52 000 et 56 000 euros bruts par an.",
      base_answer: "salary_expectation",
    });
    const { words } = await openCorrect({}, language, aDraft([salary, second]));

    const question = answerNamed("Prétentions salariales");
    expect(question.getByText(words["correct.base_answer"])).toBeTruthy();
    expect(question.queryByText(words["correct.facts"])).toBeNull();
    expect(question.getByRole("button", { name: words["correct.edit"] })).toBeTruthy();
    expect(answerNamed("Lettre de motivation").queryByText(words["correct.base_answer"])).toBeNull();
  });

  it("tells the candidate when the draft could not be loaded", async () => {
    fakeApi({ ...reviewRoutes(), ...applicationsRoutes({ waiting: [aRow()] }) });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["correct.open"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["correct.error"]);
  });
});

describe("a cover letter in paragraphs", () => {
  const body = ["Votre quai m’intéresse.", "J’ai organisé les quais de Silo Nord.", "Parlons-en."];
  const signed = "Cordialement,\nJeanne Dupont";
  const text = ["Madame, Monsieur,", ...body, signed].join("\n\n");
  const sentences = body.map((sentence) => ({ text: sentence, facts: [{ id: "#F9", text: "Quai visité." }] }));
  const letter = { ...second, sentences, text };

  it("shows each paragraph of the letter as its own block", async () => {
    await openCorrect({}, "fr", aDraft([letter]));
    const card = answerNamed("Lettre de motivation");

    for (const paragraph of ["Madame, Monsieur,", ...body, "Cordialement, Jeanne Dupont"]) {
      expect(card.getByText(paragraph).tagName).toBe("P");
    }
  });

  it("keeps the blank lines of the letter when it is edited", async () => {
    const changed = text.replace("Parlons-en.", "Je serais heureuse d’en parler.");
    const edited = { ...letter, status: "edited" as const, edited_text: changed };
    const { calls, words } = await openCorrect({ [decision(2)]: edited }, "fr", aDraft([letter]));
    const card = answerNamed("Lettre de motivation");

    fireEvent.click(card.getByRole("button", { name: words["correct.edit"] }));
    const box = card.getByLabelText(words["correct.edit_text"]) as HTMLTextAreaElement;
    expect(box.value).toBe(text);
    fireEvent.change(box, { target: { value: changed } });
    fireEvent.click(card.getByRole("button", { name: words["correct.save"] }));

    expect((await card.findByText("Je serais heureuse d’en parler.")).tagName).toBe("P");
    expect(card.getByText("J’ai organisé les quais de Silo Nord.").tagName).toBe("P");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ decision: "edit", text: changed });
  });
});

describe("deciding on an answer", () => {
  it("accepts an answer: posts accept, shows it accepted, and hides the Accept button", async () => {
    const accepted: Answer = anAnswer({ status: "accepted" });
    const { calls, words } = await openCorrect({ [decision(1)]: accepted });

    fireEvent.click(answerNamed("Pourquoi ce poste ?").getByRole("button", { name: words["correct.accept"] }));

    expect(await answerNamed("Pourquoi ce poste ?").findByText(words["correct.status.accepted"])).toBeTruthy();
    expect(answerNamed("Pourquoi ce poste ?").queryByRole("button", { name: words["correct.accept"] })).toBeNull();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/draft/1", body: { decision: "accept" } },
    ]);
  });

  it("edits an answer: the textarea holds the current text, Save sends the new one and the reason", async () => {
    const edited = anAnswer({ status: "edited", edited_text: "J’ai dirigé 40 personnes." });
    const { calls, words } = await openCorrect({ [decision(1)]: edited });
    const question = answerNamed("Pourquoi ce poste ?");

    fireEvent.click(question.getByRole("button", { name: words["correct.edit"] }));
    const box = question.getByLabelText(words["correct.edit_text"]) as HTMLTextAreaElement;
    expect(box.value).toBe(anAnswer().text);
    fireEvent.change(box, { target: { value: "J’ai dirigé 40 personnes." } });
    fireEvent.change(question.getByLabelText(words["correct.reason"]), { target: { value: "Plus direct" } });
    fireEvent.click(question.getByRole("button", { name: words["correct.save"] }));

    expect(await question.findByText(words["correct.status.edited"])).toBeTruthy();
    expect(question.getByText("J’ai dirigé 40 personnes.")).toBeTruthy();
    expect(question.queryByLabelText(words["correct.edit_text"])).toBeNull();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      {
        method: "POST",
        path: "/api/applications/1/draft/1",
        body: { decision: "edit", text: "J’ai dirigé 40 personnes.", reason: "Plus direct" },
      },
    ]);
  });

  it("does not offer Accept on an answer shown Modifiée: the edit stands", async () => {
    const edited = anAnswer({ status: "edited", edited_text: "Ingénieur IA" });
    const { words } = await openCorrect({}, "fr", aDraft([edited]));
    const question = answerNamed("Pourquoi ce poste ?");

    expect(question.getByText(words["correct.status.edited"])).toBeTruthy();
    expect(question.queryByRole("button", { name: words["correct.accept"] })).toBeNull();
    expect(question.getByRole("button", { name: words["correct.edit"] })).toBeTruthy();
  });

  it("shows a missing answer's reason and a text box, and sends the text the candidate writes", async () => {
    const reason = "Les faits ne donnent pas de date de début.";
    const missing = anAnswer({ sentences: [], text: "", status: "missing", missing: reason });
    const written = { ...missing, status: "edited" as const, edited_text: "Dès le 4 janvier." };
    const { calls, words } = await openCorrect({ [decision(1)]: written }, "fr", aDraft([missing]));
    const question = answerNamed("Pourquoi ce poste ?");

    expect(question.getByText(`À compléter : ${reason}`)).toBeTruthy();
    expect(question.queryByRole("button", { name: words["correct.accept"] })).toBeNull();
    expect((screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(question.getByLabelText(words["correct.missing_text"]), { target: { value: "Dès le 4 janvier." } });
    fireEvent.click(question.getByRole("button", { name: words["correct.save"] }));

    expect(await question.findByText(words["correct.status.edited"])).toBeTruthy();
    expect(question.getByText("Dès le 4 janvier.")).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/draft/1", body: { decision: "edit", text: "Dès le 4 janvier." } },
    ]);
    expect((screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("offers Laisser vide on a missing answer of an optional field, which enables the validation", async () => {
    const reason = "Les faits ne donnent pas d'adresse.";
    const missing = anAnswer({ sentences: [], text: "", status: "missing", missing: reason, optional: true });
    const cleared = { ...missing, status: "cleared" as const };
    const { calls, words } = await openCorrect({ [decision(1)]: cleared }, "fr", aDraft([missing]));
    const question = answerNamed("Pourquoi ce poste ?");

    expect(words["correct.clear"]).toBe("Laisser vide");
    expect((screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(question.getByRole("button", { name: words["correct.clear"] }));

    expect(await question.findByText(words["correct.status.cleared"])).toBeTruthy();
    expect(question.queryByRole("button", { name: words["correct.clear"] })).toBeNull();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/draft/1", body: { decision: "clear" } },
    ]);
    expect((screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("offers no Laisser vide on a missing answer of a required field: it stays À compléter", async () => {
    const missing = anAnswer({ sentences: [], text: "", status: "missing", missing: "Rien.", optional: false });
    const { words } = await openCorrect({}, "fr", aDraft([missing]));
    const question = answerNamed("Pourquoi ce poste ?");

    expect(question.getByText(words["correct.status.missing"])).toBeTruthy();
    expect(question.queryByRole("button", { name: words["correct.clear"] })).toBeNull();
    expect((screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("sends an edit without a reason when none is typed", async () => {
    const edited = anAnswer({ status: "edited", edited_text: "Court." });
    const { calls, words } = await openCorrect({ [decision(1)]: edited });
    const question = answerNamed("Pourquoi ce poste ?");

    fireEvent.click(question.getByRole("button", { name: words["correct.edit"] }));
    fireEvent.change(question.getByLabelText(words["correct.edit_text"]), { target: { value: "Court." } });
    fireEvent.click(question.getByRole("button", { name: words["correct.save"] }));

    await question.findByText(words["correct.status.edited"]);
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ decision: "edit", text: "Court." });
  });

  it("rejects only with a reason, waits for the new draft, and keeps the sibling answers", async () => {
    const accepted = anAnswer({ status: "accepted" });
    const redrafted: Answer = { ...second, text: "Un nouveau quai.", sentences: [{ text: "Un nouveau quai.", facts: [] }] };
    let release: () => void = () => {};
    const { calls, words } = await openCorrect(
      { [decision(2)]: () => new Promise<Answer>((resolve) => (release = () => resolve(redrafted))) },
      "fr",
      aDraft([accepted, { ...second, status: "pending" }]),
    );
    const letter = answerNamed("Lettre de motivation");

    fireEvent.click(letter.getByRole("button", { name: words["correct.reject"] }));
    const regenerate = letter.getByRole("button", { name: words["correct.regenerate"] }) as HTMLButtonElement;
    expect(regenerate.disabled).toBe(true);
    fireEvent.change(letter.getByLabelText(words["correct.reject_reason"]), { target: { value: "  " } });
    expect(regenerate.disabled).toBe(true);
    fireEvent.change(letter.getByLabelText(words["correct.reject_reason"]), { target: { value: "Trop vague" } });
    expect(regenerate.disabled).toBe(false);
    fireEvent.click(regenerate);

    await waitFor(() =>
      expect((letter.getByRole("button", { name: words["correct.regenerating"] }) as HTMLButtonElement).disabled).toBe(true),
    );
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/draft/2", body: { decision: "reject", reason: "Trop vague" } },
    ]);
    // ... the answer text is the one from the response, once it comes
    release();
    expect(await letter.findByText("Un nouveau quai.")).toBeTruthy();
    expect(letter.queryByLabelText(words["correct.reject_reason"])).toBeNull();
    expect(answerNamed("Pourquoi ce poste ?").getByText(words["correct.status.accepted"])).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("tells the candidate when an answer could not be drafted again, and leaves the others alone", async () => {
    const { words } = await openCorrect({
      [decision(1)]: new Response("bad gateway", { status: 502 }),
    });
    const question = answerNamed("Pourquoi ce poste ?");

    fireEvent.click(question.getByRole("button", { name: words["correct.reject"] }));
    fireEvent.change(question.getByLabelText(words["correct.reject_reason"]), { target: { value: "Faux" } });
    fireEvent.click(question.getByRole("button", { name: words["correct.regenerate"] }));

    expect((await question.findByRole("alert")).textContent).toBe(words["correct.decision_failed"]);
    expect(answerNamed("Lettre de motivation").queryByRole("alert")).toBeNull();
    expect((question.getByRole("button", { name: words["correct.regenerate"] }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("cannot accept an answer that was rejected and not drafted again", async () => {
    const { words } = await openCorrect({}, "fr", aDraft([anAnswer({ status: "rejected" })]));

    const accept = answerNamed("Pourquoi ce poste ?").getByRole("button", { name: words["correct.accept"] });
    expect((accept as HTMLButtonElement).disabled).toBe(true);
  });

  it("asks for a short cover letter on the cover letter card only and shows it is being rewritten", async () => {
    const shortLetter: Answer = {
      ...second,
      status: "pending",
      text: "Madame, Monsieur,\n\nVersion courte.\n\nCordialement,\nJeanne Dupont",
      sentences: [{ text: "Version courte.", facts: [{ id: "#F9", text: "Quai de Brindille visité en 2025." }] }],
    };
    let release: () => void = () => {};
    const { calls, words } = await openCorrect(
      {
        "POST /api/applications/1/draft/2/short": () =>
          new Promise<Answer>((resolve) => (release = () => resolve(shortLetter))),
      },
      "fr",
      aDraft([anAnswer(), { ...second, status: "accepted" }]),
    );

    expect(answerNamed("Pourquoi ce poste ?").queryByRole("button", { name: words["correct.short"] })).toBeNull();
    const letter = answerNamed("Lettre de motivation");
    const shortButton = letter.getByRole("button", { name: words["correct.short"] }) as HTMLButtonElement;
    fireEvent.click(shortButton);

    await waitFor(() =>
      expect((letter.getByRole("button", { name: words["correct.rewriting"] }) as HTMLButtonElement).disabled).toBe(
        true,
      ),
    );
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/draft/2/short", body: undefined },
    ]);

    release();
    expect(await letter.findByText("Version courte.")).toBeTruthy();
    expect(letter.getByText(words["correct.status.pending"])).toBeTruthy();
  });

  it("lets the candidate switch a letter to its formal closing, on the letter's card only", async () => {
    const formal: Answer = {
      ...second,
      formal: true,
      text: "Madame, Monsieur,\n\nVotre équipe.\n\nJe vous prie d'agréer, Madame, Monsieur, mes salutations distinguées.",
    };
    const { calls, words } = await openCorrect(
      { "POST /api/applications/1/draft/2/formal": formal },
      "fr",
      aDraft([anAnswer(), second]),
    );

    expect(answerNamed("Pourquoi ce poste ?").queryByRole("checkbox", { name: words["correct.formal"] })).toBeNull();
    const letter = answerNamed("Lettre de motivation");
    const box = letter.getByRole("checkbox", { name: words["correct.formal"] }) as HTMLInputElement;
    expect(box.checked).toBe(false);
    fireEvent.click(box);

    expect(await letter.findByText(/salutations distinguées/)).toBeTruthy();
    expect((letter.getByRole("checkbox", { name: words["correct.formal"] }) as HTMLInputElement).checked).toBe(true);
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/draft/2/formal", body: { formal: true } },
    ]);
  });
});

describe("the answers gate", () => {
  it("disables Validate while an answer is pending and enables it once all are accepted or edited", async () => {
    const answered = [anAnswer({ status: "accepted" }), second];
    const { words } = await openCorrect(
      { [decision(2)]: { ...second, status: "edited", edited_text: "Votre quai." } },
      "fr",
      aDraft(answered),
    );
    const validate = screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement;
    expect(validate.disabled).toBe(true);

    const letter = answerNamed("Lettre de motivation");
    fireEvent.click(letter.getByRole("button", { name: words["correct.edit"] }));
    fireEvent.change(letter.getByLabelText(words["correct.edit_text"]), { target: { value: "Votre quai." } });
    fireEvent.click(letter.getByRole("button", { name: words["correct.save"] }));

    await waitFor(() => expect(validate.disabled).toBe(false));
  });

  it("stays disabled while an answer is rejected", async () => {
    const { words } = await openCorrect({}, "fr", aDraft([anAnswer({ status: "accepted" }), { ...second, status: "rejected" }]));

    expect((screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement).disabled).toBe(true);
  });

  it.each(["fr", "en"] as const)(
    "validates the answers, calls answers-checked and returns to the dashboard, in %s",
    async (language) => {
      let board = applicationsRoutes({ waiting: [aRow()] });
      const calls = fakeApi({
        ...reviewRoutes(),
        "GET /api/applications": () => board["GET /api/applications"],
        [DRAFT]: aDraft([anAnswer({ status: "accepted" }), { ...second, status: "edited", edited_text: "Oui." }]),
        [CHECKED]: () => {
          board = applicationsRoutes({ waiting: [aRow({ state: "answers_checked" })] });
          return new Response(null, { status: 204 });
        },
      });
      if (language === "en") localStorage.setItem("applai.language", "en");
      const words = wordsOf(language);
      render(<App />);
      fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
      fireEvent.click(await screen.findByRole("button", { name: words["correct.open"] }));
      const validate = (await screen.findByRole("button", { name: words["correct.validate"] })) as HTMLButtonElement;
      expect(validate.disabled).toBe(false);

      fireEvent.click(validate);

      expect(await screen.findByText(words["applications.state.answers_checked"])).toBeTruthy();
      expect(screen.queryByRole("button", { name: words["correct.open"] })).toBeNull();
      expect(calls.filter((c) => c.method === "POST")).toEqual([
        { method: "POST", path: "/api/applications/1/answers-checked", body: undefined },
      ]);
    },
  );

  it("enables Validate when the draft has no answer", async () => {
    const { words } = await openCorrect({}, "fr", aDraft([]));

    expect((screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("posts answers-checked once when Validate is clicked twice", async () => {
    let release: (reply: Response) => void = () => {};
    const pending = new Promise<Response>((resolve) => (release = resolve));
    const { calls, words } = await openCorrect({ [CHECKED]: () => pending }, "fr", aDraft([anAnswer({ status: "accepted" })]));
    const validate = screen.getByRole("button", { name: words["correct.validate"] }) as HTMLButtonElement;

    fireEvent.click(validate);
    fireEvent.click(validate);

    expect(calls.filter((c) => c.path.endsWith("/answers-checked"))).toHaveLength(1);
    expect(validate.disabled).toBe(true);
    release(new Response("no", { status: 409 }));
    await waitFor(() => expect(validate.disabled).toBe(false));
  });

  it("stays on the screen and says so when the gate refuses", async () => {
    const { words } = await openCorrect(
      { [CHECKED]: new Response("no", { status: 409 }) },
      "fr",
      aDraft([anAnswer({ status: "accepted" })]),
    );

    fireEvent.click(screen.getByRole("button", { name: words["correct.validate"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(words["correct.validate_failed"]);
    expect(screen.getByRole("heading", { name: "Chef de quai" })).toBeTruthy();
  });

  it("offers no button that fills or sends the form", async () => {
    const { words } = await openCorrect();

    const names = screen.getAllByRole("button").map((button) => button.textContent);
    const allowed = [
      "nav.review",
      "nav.applications",
      "nav.generate",
      "nav.insights",
      "nav.settings",
      "correct.back",
      "correct.accept",
      "correct.edit",
      "correct.reject",
      "correct.short",
      "correct.rewrite",
      "correct.validate",
    ].map((key) => words[key as keyof typeof words]);
    expect(names.filter((name) => !allowed.includes(name ?? ""))).toEqual([]);
    expect(screen.queryByRole("button", { name: /fill|send|submit|rempli|envoy|soumett/i })).toBeNull();
  });
});

describe("while the CV is adapted again", () => {
  const answers: Answer[] = [anAnswer({ status: "accepted" }), second];
  const running = aDraft(answers, { cv_tailoring: true, cv_warning: "cv_untailored: 1 em or en dash found" });
  const ended = aDraft(answers, { cv_tailoring: false, cv_photo: "with", cv_changes: [aCvChange()] });
  const reads = (calls: { method: string; path: string }[]) =>
    calls.filter((c) => c.method === "GET" && c.path.endsWith("/draft")).length;
  const later = (ms = 3000) => act(() => vi.advanceTimersByTimeAsync(ms));
  const validate = () => screen.queryByRole("button", { name: fr["correct.validate"] });
  const adapting = () => screen.queryByRole("status");

  /** The Correct screen opened while the tailoring runs; served.draft is what the next read gets. */
  async function openRunning(routes: Record<string, unknown> = {}) {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const served: { draft: Draft | Promise<Draft> | number } = { draft: running };
    const read = () =>
      typeof served.draft === "number" ? new Response("down", { status: served.draft }) : served.draft;
    const { calls } = await openCorrect({ [DRAFT]: read, ...routes });
    return { calls, served };
  }

  afterEach(() => {
    vi.useRealTimers();
  });

  it.each(["fr", "en"] as const)("says so, offers no Validate and reads the draft again, in %s", async (language) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { calls, words } = await openCorrect({}, language, running);

    expect(adapting()?.textContent).toBe(words["correct.tailoring"]);
    expect(screen.queryByRole("button", { name: words["correct.validate"] })).toBeNull();
    expect(reads(calls)).toBe(1);
    await later();
    await later();
    expect(reads(calls)).toBe(3);
  });

  it("shows the new CV changes once it ends, keeps the answer being typed, and stops reading", async () => {
    const { calls, served } = await openRunning();
    const letter = answerNamed("Lettre de motivation");
    fireEvent.click(letter.getByRole("button", { name: fr["correct.edit"] }));
    fireEvent.change(letter.getByLabelText(fr["correct.edit_text"]), { target: { value: "Je tape encore." } });

    served.draft = ended;
    await later();

    expect(screen.getByText("Réduit les retards de livraison de 20 %.")).toBeTruthy();
    expect(screen.queryByText(/1 em or en dash/)).toBeNull();
    expect(adapting()).toBeNull();
    expect(validate()).not.toBeNull();
    expect((letter.getByLabelText(fr["correct.edit_text"]) as HTMLTextAreaElement).value).toBe("Je tape encore.");
    const before = reads(calls);
    await later(9000);
    expect(reads(calls)).toBe(before);
  });

  it("shows the failure once it ends", async () => {
    const { served } = await openRunning();

    served.draft = { ...running, cv_tailoring: false, draft_error: "agent cv_tailoring failed: timeout" };
    await later();

    expect(screen.getByText(/agent cv_tailoring failed: timeout/)).toBeTruthy();
    expect(adapting()).toBeNull();
    expect(validate()).not.toBeNull();
  });

  it("says a read failed, keeps reading, and stops saying it once applAI is back from a restart", async () => {
    const { served } = await openRunning();

    served.draft = 502;
    await later();
    expect(screen.getByRole("alert").textContent).toBe(fr["correct.error"]);
    expect(adapting()).not.toBeNull();
    expect(validate()).toBeNull();

    served.draft = { ...running, cv_tailoring: false };
    await later();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(adapting()).toBeNull();
    expect(validate()).not.toBeNull();
  });

  const { cv_tailoring: _, ...written } = running; // only a read of the draft says it

  it("keeps saying it after a title line set meanwhile", async () => {
    await openRunning({ "POST /api/applications/1/cv/headline": { ...written, cv_headline: "Data lead" } });
    const block = within(screen.getByRole("region", { name: fr["cv.title"] }));

    fireEvent.click(block.getByRole("button", { name: fr["cv.headline_edit"] }));
    fireEvent.change(block.getByLabelText(fr["cv.headline"]), { target: { value: "Data lead" } });
    fireEvent.click(block.getByRole("button", { name: fr["correct.save"] }));

    expect(await block.findByText("Data lead")).toBeTruthy();
    expect(adapting()).not.toBeNull();
    expect(validate()).toBeNull();
  });

  it("keeps saying it after a rewrite meanwhile", async () => {
    const rewritten = { ...written, answers: [anAnswer({ text: "Nouveau texte." }), second] };
    await openRunning({ "POST /api/applications/1/rewrite": rewritten });

    fireEvent.change(screen.getByLabelText(fr["correct.instruction_label"]), { target: { value: "Plus court." } });
    fireEvent.click(screen.getByRole("button", { name: fr["correct.rewrite"] }));

    expect(await screen.findByText("Nouveau texte.")).toBeTruthy();
    expect(adapting()).not.toBeNull();
    expect(validate()).toBeNull();
  });

  it("drops a read sent before a decision made meanwhile", async () => {
    const accepted = { ...second, status: "accepted" as const };
    const { served } = await openRunning({ [decision(2)]: accepted });
    let release: (draft: Draft) => void = () => {};
    served.draft = new Promise<Draft>((resolve) => (release = resolve));
    await later();

    const letter = answerNamed("Lettre de motivation");
    fireEvent.click(letter.getByRole("button", { name: fr["correct.accept"] }));
    await letter.findByText(fr["correct.status.accepted"]);
    await act(async () => release(running));

    expect(letter.getByText(fr["correct.status.accepted"])).toBeTruthy();
  });
});

describe("the CV block", () => {
  const reword = aCvChange();
  const drop = aCvChange({ id: 11, op: "drop", path: "experience[0].bullets[2]", old_text: "Animation d’un atelier.", new_text: null, facts: [] });
  const reorder = aCvChange({
    id: 12,
    op: "reorder",
    path: "skills",
    old_text: "[]",
    new_text: "[]",
    old_items: ["SQL", "Python"],
    new_items: ["Python", "SQL"],
    facts: [],
  });
  const tailored = (changes = [reword, drop, reorder]) =>
    aDraft([anAnswer({ status: "accepted" })], {
      cv_headline: "Analytics engineer",
      cv_photo: "with",
      cv_photo_reason: "Entreprise française.",
      cv_changes: changes,
    });
  const change = (id: number) => `POST /api/applications/1/cv/changes/${id}`;
  const block = () => within(screen.getByRole("region", { name: fr["cv.title"] }));
  const rowOf = (text: string) => within(screen.getByText(text).closest("li") as HTMLElement);

  it("shows the headline, a reword before and after with its facts, the new order and the dropped line", async () => {
    await openCorrect({}, "fr", tailored());

    expect(block().getByText("Analytics engineer")).toBeTruthy();
    expect(block().getByText(reword.old_text)).toBeTruthy();
    expect(block().getByText(reword.new_text as string)).toBeTruthy();
    expect(block().getByText(/Retards de livraison réduits de 20 %/)).toBeTruthy();
    expect(block().getAllByRole("listitem").map((item) => item.textContent)).toEqual(
      expect.arrayContaining([expect.stringContaining("Animation d’un atelier.")]),
    );
    expect(block().getByText(/Python/).closest("ol")?.textContent).toBe("PythonSQL");
    expect(block().getByText("Entreprise française.")).toBeTruthy();
  });

  it("rejects a change with a reason through the reject route", async () => {
    const rejected = { ...reword, status: "rejected" };
    const { calls } = await openCorrect({ [change(10)]: rejected }, "fr", tailored());
    const row = rowOf(reword.new_text as string);

    fireEvent.click(row.getByRole("button", { name: fr["cv.reject"] }));
    fireEvent.change(row.getByLabelText(fr["correct.reject_reason"]), { target: { value: "Trop vague" } });
    fireEvent.click(row.getByRole("button", { name: fr["cv.reject_confirm"] }));

    expect(await row.findByText(fr["correct.status.rejected"])).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/cv/changes/10", body: { decision: "reject", reason: "Trop vague" } },
    ]);
  });

  it("edits a reword's text and the headline", async () => {
    const edited = { ...reword, status: "edited", edited_text: "Réduit les retards de 20 %." };
    const { calls } = await openCorrect(
      {
        [change(10)]: edited,
        "POST /api/applications/1/cv/headline": { ...tailored(), cv_headline: "Data lead" },
      },
      "fr",
      tailored(),
    );
    const row = rowOf(reword.new_text as string);

    fireEvent.click(row.getByRole("button", { name: fr["correct.edit"] }));
    fireEvent.change(row.getByLabelText(fr["correct.edit_text"]), { target: { value: "Réduit les retards de 20 %." } });
    fireEvent.click(row.getByRole("button", { name: fr["correct.save"] }));
    expect(await row.findByText("Réduit les retards de 20 %.")).toBeTruthy();

    fireEvent.click(block().getByRole("button", { name: fr["cv.headline_edit"] }));
    fireEvent.change(block().getByLabelText(fr["cv.headline"]), { target: { value: "Data lead" } });
    fireEvent.click(block().getByRole("button", { name: fr["correct.save"] }));
    expect(await block().findByText("Data lead")).toBeTruthy();

    expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([
      { decision: "edit", text: "Réduit les retards de 20 %." },
      { text: "Data lead" },
    ]);
  });

  it("shows the intro before and after with its facts, and goes back to the original intro", async () => {
    const intro = aCvChange({
      id: 13,
      op: "intro",
      path: "summary",
      old_text: "Ingénieure data depuis six ans.",
      new_text: "Ingénieure data, je fiabilise les délais de livraison.",
      facts: [{ id: "F3", text: "Prévision des délais pour 120 entrepôts." }],
    });
    const { calls } = await openCorrect({ [change(13)]: { ...intro, status: "rejected" } }, "fr", tailored([intro]));
    const row = rowOf(intro.new_text as string);

    expect(row.getByText(fr["cv.op.intro"])).toBeTruthy();
    expect(row.getByText(intro.old_text)).toBeTruthy();
    expect(row.getByText(/120 entrepôts/)).toBeTruthy();
    expect(row.getByRole("button", { name: fr["correct.edit"] })).toBeTruthy();
    fireEvent.click(row.getByRole("button", { name: fr["cv.intro_back"] }));
    fireEvent.change(row.getByLabelText(fr["correct.reject_reason"]), { target: { value: "La mienne" } });
    fireEvent.click(row.getByRole("button", { name: fr["cv.intro_back"] }));

    expect(await row.findByText(fr["correct.status.rejected"])).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/cv/changes/13", body: { decision: "reject", reason: "La mienne" } },
    ]);
  });

  it("offers a reorder and a drop no edit, and keeps Validate off until each change is decided", async () => {
    await openCorrect({}, "fr", tailored());
    const validate = () => screen.getByRole("button", { name: fr["correct.validate"] }) as HTMLButtonElement;

    expect(rowOf("Animation d’un atelier.").queryByRole("button", { name: fr["correct.edit"] })).toBeNull();
    expect(validate().disabled).toBe(true);
  });

  it("enables Validate once every change is decided and hides Accept on accepted CV changes", async () => {
    const accepted = { ...reword, status: "accepted" as const };
    const { calls } = await openCorrect({ [change(10)]: accepted }, "fr", tailored([reword, { ...drop, status: "rejected" }]));
    const row = rowOf(reword.new_text as string);

    fireEvent.click(row.getByRole("button", { name: fr["correct.accept"] }));

    expect(await row.findByText(fr["correct.status.accepted"])).toBeTruthy();
    expect(row.queryByRole("button", { name: fr["correct.accept"] })).toBeNull();
    expect((screen.getByRole("button", { name: fr["correct.validate"] }) as HTMLButtonElement).disabled).toBe(false);
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/cv/changes/10", body: { decision: "accept" } },
    ]);
  });

  it("switches the photo and shows its reason", async () => {
    const without = { ...tailored(), cv_photo: "without" };
    const { calls } = await openCorrect({ "POST /api/applications/1/cv/photo": without }, "fr", tailored());

    fireEvent.click(block().getByRole("button", { name: fr["cv.photo_without"] }));

    expect(await block().findByText(fr["cv.photo.without"])).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/cv/photo", body: { photo: "without" } },
    ]);
  });

  it("has no CV block when nothing was tailored", async () => {
    await openCorrect();

    expect(screen.queryByRole("region", { name: fr["cv.title"] })).toBeNull();
  });

  it("says which check dropped the tailoring and sets a title line without one", async () => {
    const untailored = aDraft([anAnswer({ status: "accepted" })], { cv_warning: "cv_untailored: 1 em or en dash found" });
    const headlined = { ...untailored, cv_headline: "Data lead", cv_photo: "without" as const, cv_warning: null };
    const { calls } = await openCorrect({ "POST /api/applications/1/cv/headline": headlined }, "fr", untailored);
    const why = fr["message.cv_untailored"].replace("{detail}", " 1 em or en dash found");

    expect(block().getByText(fr["validation.cv_warning"].replace("{warning}", why))).toBeTruthy();
    expect(block().queryByRole("button", { name: fr["cv.photo_with"] })).toBeNull();
    fireEvent.click(block().getByRole("button", { name: fr["cv.headline_edit"] }));
    fireEvent.change(block().getByLabelText(fr["cv.headline"]), { target: { value: "Data lead" } });
    fireEvent.click(block().getByRole("button", { name: fr["correct.save"] }));

    expect(await block().findByText("Data lead")).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{ text: "Data lead" }]);
  });
});

describe("highlight remarks and rewrite", () => {
  const REWRITE = "POST /api/applications/1/rewrite";

  function selectPassage(container: HTMLElement, passage: string) {
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const idx = (node.textContent ?? "").indexOf(passage);
      if (idx !== -1) {
        const range = document.createRange();
        range.setStart(node, idx);
        range.setEnd(node, idx + passage.length);
        window.getSelection()?.removeAllRanges();
        window.getSelection()?.addRange(range);
        fireEvent.mouseUp(container);
        return;
      }
    }
    throw new Error(`Passage not found: ${passage}`);
  }

  function addRemark(cardName: string, passage: string, text: string, words: typeof fr, keep = true) {
    const card = answerNamed(cardName);
    selectPassage(card.getByRole("region", { name: words["correct.highlight_area"].replace("{label}", cardName) }), passage);
    const bubble = within(card.getByRole("dialog", { name: words["correct.remark_bubble"] }));
    const save = bubble.getByRole("button", { name: words["correct.save"] }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    const box = bubble.getByLabelText(words["correct.remark_keep"]) as HTMLInputElement;
    expect(box.checked).toBe(true);
    if (!keep) fireEvent.click(box);
    fireEvent.change(bubble.getByLabelText(words["correct.remark_label"]), { target: { value: text } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
  }

  it("opens a bubble on selection and highlights the saved passage with its remark", async () => {
    const { words } = await openCorrect();
    const question = answerNamed("Pourquoi ce poste ?");

    addRemark("Pourquoi ce poste ?", "les quais", "Trop vague", words);

    expect(question.queryByRole("dialog")).toBeNull();
    expect(question.getByText("les quais").tagName).toBe("MARK");
    expect(question.getByText("Trop vague")).toBeTruthy();
  });

  it("sends two remarks on two texts and an instruction in one call, then clears them", async () => {
    const rewritten = aDraft([
      anAnswer({ id: 1, text: "J’ai dirigé un entrepôt de 40 personnes.", status: "pending" }),
      { ...second, id: 2, text: "Votre entrepôt répond à mon parcours.", status: "pending" },
    ]);
    const { calls, words } = await openCorrect(
      { [REWRITE]: rewritten },
      "fr",
      aDraft([anAnswer({ status: "accepted" }), { ...second, status: "edited", edited_text: "Votre quai est proche." }]),
    );

    addRemark("Pourquoi ce poste ?", "40 personnes", "Préciser le rôle", words, true);
    addRemark("Lettre de motivation", "proche", "Pour cette offre seulement", words, false);
    fireEvent.change(screen.getByLabelText(words["correct.instruction_label"]), { target: { value: "Ton plus direct" } });
    fireEvent.click(screen.getByRole("button", { name: words["correct.rewrite"] }));

    await screen.findByText("J’ai dirigé un entrepôt de 40 personnes.");
    expect(screen.getByText("Votre entrepôt répond à mon parcours.")).toBeTruthy();
    expect(calls.filter((c) => c.path.endsWith("/rewrite"))).toEqual([
      {
        method: "POST",
        path: "/api/applications/1/rewrite",
        body: {
          remarks: [
            { answer_id: 1, passage: "40 personnes", text: "Préciser le rôle", keep: true },
            { answer_id: 2, passage: "proche", text: "Pour cette offre seulement", keep: false },
          ],
          instruction: "Ton plus direct",
        },
      },
    ]);
    expect(answerNamed("Pourquoi ce poste ?").getByText(words["correct.status.pending"])).toBeTruthy();
    expect(screen.queryByText("Préciser le rôle")).toBeNull();
    expect((screen.getByLabelText(words["correct.instruction_label"]) as HTMLInputElement).value).toBe("");
    expect(document.querySelectorAll("mark")).toHaveLength(0);
  });

  it("removes a remark and its highlight so it is not sent", async () => {
    const rewritten = aDraft([anAnswer({ text: "Nouveau texte.", status: "pending" }), second]);
    const { calls, words } = await openCorrect({ [REWRITE]: rewritten });
    const question = answerNamed("Pourquoi ce poste ?");

    addRemark("Pourquoi ce poste ?", "les quais", "Trop vague", words);
    addRemark("Pourquoi ce poste ?", "20 %", "Chiffre à expliquer", words);
    fireEvent.click(question.getByRole("button", { name: words["correct.remark_remove"].replace("{passage}", "les quais") }));

    expect(question.queryByText("Trop vague")).toBeNull();
    expect(Array.from(document.querySelectorAll("mark")).map((m) => m.textContent)).toEqual(["20 %"]);

    fireEvent.click(screen.getByRole("button", { name: words["correct.rewrite"] }));
    await screen.findByText("Nouveau texte.");
    expect(calls.find((c) => c.path.endsWith("/rewrite"))?.body).toEqual({
      remarks: [{ answer_id: 1, passage: "20 %", text: "Chiffre à expliquer", keep: true }],
    });
  });

  it("keeps the button busy while rewriting, preserves remarks on failure, and retries cleanly", async () => {
    let rejectCall: () => void = () => {};
    let attempt = 0;
    const rewritten = aDraft([anAnswer({ text: "Texte réécrit.", status: "pending" }), second]);
    const { calls, words } = await openCorrect({
      [REWRITE]: () =>
        ++attempt === 1
          ? new Promise<Response>((resolve) => (rejectCall = () => resolve(new Response("bad gateway", { status: 502 }))))
          : rewritten,
    });

    addRemark("Pourquoi ce poste ?", "les quais", "Trop vague", words);
    fireEvent.change(screen.getByLabelText(words["correct.instruction_label"]), { target: { value: "Plus court" } });
    fireEvent.click(screen.getByRole("button", { name: words["correct.rewrite"] }));

    const busy = (await screen.findByRole("button", { name: words["correct.rewriting"] })) as HTMLButtonElement;
    expect(busy.disabled).toBe(true);
    expect(busy.getAttribute("aria-busy")).toBe("true");
    fireEvent.click(busy);
    expect(calls.filter((c) => c.path.endsWith("/rewrite"))).toHaveLength(1);

    rejectCall();
    expect((await screen.findByRole("alert")).textContent).toBe(words["correct.rewrite_failed"]);
    expect(answerNamed("Pourquoi ce poste ?").getByText("Trop vague")).toBeTruthy();
    expect(answerNamed("Pourquoi ce poste ?").getByText("les quais").tagName).toBe("MARK");
    expect((screen.getByLabelText(words["correct.instruction_label"]) as HTMLInputElement).value).toBe("Plus court");

    fireEvent.click(screen.getByRole("button", { name: words["correct.rewrite"] }));
    await screen.findByText("Texte réécrit.");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(calls.filter((c) => c.path.endsWith("/rewrite"))).toHaveLength(2);
  });

  it.each(["fr", "en"] as const)(
    "supports keyboard selection with Shift + arrows, Enter to open the bubble, and accessible names in %s",
    async (language) => {
      const { words } = await openCorrect({}, language);
      const question = answerNamed("Pourquoi ce poste ?");
      const area = question.getByRole("region", { name: words["correct.highlight_area"].replace("{label}", "Pourquoi ce poste ?") });

      area.focus();
      for (let i = 0; i < 5; i++) fireEvent.keyDown(area, { key: "ArrowRight" });
      for (let i = 0; i < 8; i++) fireEvent.keyDown(area, { key: "ArrowRight", shiftKey: true });
      fireEvent.keyDown(area, { key: "Enter" });

      const dialog = question.getByRole("dialog", { name: words["correct.remark_bubble"] });
      expect(within(dialog).getByText(words["correct.remark_passage"].replace("{passage}", "organisé"))).toBeTruthy();
      fireEvent.keyDown(dialog, { key: "Escape" });
      expect(question.queryByRole("dialog")).toBeNull();

      fireEvent.keyDown(area, { key: "Enter" });
      const reopen = within(question.getByRole("dialog", { name: words["correct.remark_bubble"] }));
      fireEvent.change(reopen.getByLabelText(words["correct.remark_label"]), { target: { value: "Verbe faible" } });
      fireEvent.click(reopen.getByRole("button", { name: words["correct.save"] }));

      expect(question.getByText("organisé").tagName).toBe("MARK");
      expect(question.getByText("Verbe faible")).toBeTruthy();
      expect(question.getByRole("button", { name: words["correct.remark_remove"].replace("{passage}", "organisé") })).toBeTruthy();
    },
  );

  it("disables Rewrite when empty and sends an instruction alone when typed", async () => {
    const rewritten = aDraft([anAnswer({ text: "Direct.", status: "pending" }), second]);
    const { calls, words } = await openCorrect({ [REWRITE]: rewritten });
    const button = screen.getByRole("button", { name: words["correct.rewrite"] }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText(words["correct.instruction_label"]), { target: { value: "  Ton plus direct  " } });
    expect(button.disabled).toBe(false);
    fireEvent.click(button);

    await screen.findByText("Direct.");
    expect(calls.find((c) => c.path.endsWith("/rewrite"))?.body).toEqual({ instruction: "Ton plus direct" });
  });

  it("closes an open bubble when editing or when the answer text changes, and handles container-level selections", async () => {
    const shortLetter: Answer = { ...second, text: "Version courte.", sentences: [{ text: "Version courte.", facts: [] }] };
    const { words } = await openCorrect({ "POST /api/applications/1/draft/2/short": shortLetter });
    const letter = answerNamed("Lettre de motivation");
    const area = letter.getByRole("region", { name: words["correct.highlight_area"].replace("{label}", "Lettre de motivation") });

    const range = document.createRange();
    range.setStart(area, 0);
    range.setEnd(area, 1);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    fireEvent.mouseUp(area);
    expect(within(letter.getByRole("dialog", { name: words["correct.remark_bubble"] })).getByText(words["correct.remark_passage"].replace("{passage}", second.text))).toBeTruthy();

    fireEvent.click(letter.getByRole("button", { name: words["correct.edit"] }));
    expect(letter.queryByRole("dialog")).toBeNull();
    fireEvent.click(letter.getByRole("button", { name: words["correct.cancel"] }));
    expect(letter.queryByRole("dialog")).toBeNull();

    selectPassage(area, "Votre quai");
    expect(letter.getByRole("dialog", { name: words["correct.remark_bubble"] })).toBeTruthy();
    fireEvent.click(letter.getByRole("button", { name: words["correct.short"] }));
    await letter.findByText("Version courte.");
    expect(letter.queryByRole("dialog")).toBeNull();
  });
});
