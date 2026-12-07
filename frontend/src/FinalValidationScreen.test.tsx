import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import type { FormReview } from "./api";
import { aFormReview, aReviewedField, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "./fake-api";
import en from "./locales/en.json";
import fr from "./locales/fr.json";

afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

const wordsOf = (language: "fr" | "en") => (language === "en" ? en : fr);

async function openValidation(routes: Record<string, unknown> = {}, language: "fr" | "en" = "fr", review: FormReview = aFormReview()) {
  const row = aRow({ id: review.application_id, state: review.state, form_url: review.form_url });
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes({ waiting: [row] }),
    [`GET /api/applications/${review.application_id}/review`]: review,
    ...routes,
  });
  if (language === "en") localStorage.setItem("applai.language", "en");
  const words = wordsOf(language);
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
  fireEvent.click(await screen.findByRole("button", { name: words["validation.open"] }));
  await screen.findByRole("heading", { name: review.title });
  return { calls, words };
}

describe("FinalValidationScreen", () => {
  it("shows each paragraph of a filled cover letter as its own block", async () => {
    const letter = "Madame, Monsieur,\n\nVotre quai m’intéresse.\n\nCordialement,\nJeanne Dupont";
    const field = aReviewedField({ label: "Lettre de motivation", type: "textarea", value: letter });
    await openValidation({}, "fr", aFormReview({ fields: [field] }));

    for (const paragraph of ["Madame, Monsieur,", "Votre quai m’intéresse.", "Cordialement, Jeanne Dupont"]) {
      expect(screen.getByText(paragraph).tagName).toBe("P");
    }
  });

  it("shows Check only for reviewed, form_checked and validated rows, and Back reloads the board", async () => {
    const calls = fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({
        in_progress: [aRow({ id: 5, offer_id: 5, state: "filled" })],
        waiting: [
          aRow({ id: 1, offer_id: 1, state: "reviewed" }), aRow({ id: 2, offer_id: 2, state: "form_checked" }),
          aRow({ id: 3, offer_id: 3, state: "validated" }), aRow({ id: 4, offer_id: 4, state: "drafted" }),
        ],
        sent: [aRow({ id: 6, offer_id: 6, state: "sent" })],
      }),
      "GET /api/applications/1/review": aFormReview(),
    });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    const buttons = await screen.findAllByRole("button", { name: fr["validation.open"] });
    expect(buttons).toHaveLength(3);

    fireEvent.click(buttons[0] as HTMLElement);
    await screen.findByRole("heading", { name: "Chef de quai" });
    fireEvent.click(screen.getByRole("button", { name: fr["correct.back"] }));
    await screen.findAllByRole("region");
    expect(calls.filter((c) => c.method === "GET" && c.path === "/api/applications")).toHaveLength(2);
  });

  it.each(["fr", "en"] as const)("shows offer links, problems, fields, PDFs, missing file and screenshot in %s", async (language) => {
    const review = aFormReview({
      fields: [
        aReviewedField(),
        aReviewedField({ field: 1, label: "Compétences", type: "checkbox", value: ["Python", "SQL"] }),
        aReviewedField({ field: 2, label: "CV", type: "file", value: null, file: "cv-camille.pdf", slot: "cv" }),
        aReviewedField({ field: 3, label: "Lettre", type: "file", value: null, file: null, slot: "cover_letter" }),
      ],
      problems: [
        { severity: "blocking", field: "Lettre", message: "Fichier obligatoire absent." },
        { severity: "warning", field: "Compétences", message: "Vérifier l’ordre." },
      ],
    });
    const { words } = await openValidation({}, language, review);

    expect(screen.getByRole("link", { name: words["applications.offer"] }).getAttribute("href")).toBe(review.url);
    expect(screen.getByRole("link", { name: words["applications.form"] }).getAttribute("href")).toBe(review.form_url);
    expect(screen.getByText(words["validation.severity.blocking"])).toBeTruthy();
    expect(screen.getByText("Fichier obligatoire absent.")).toBeTruthy();
    expect(screen.getByText(words["validation.severity.warning"])).toBeTruthy();
    expect(screen.getByText("Vérifier l’ordre.")).toBeTruthy();
    expect(screen.getByText("camille@example.org")).toBeTruthy();
    expect(screen.getByText("Python, SQL")).toBeTruthy();
    expect(screen.getByText("cv-camille.pdf")).toBeTruthy();
    expect(screen.getByText(words["validation.field.missing_file"])).toBeTruthy();
    for (const name of [words["validation.field.see_cv"], words["validation.field.see_cover_letter"]]) {
      expect(screen.getByRole("button", { name }).querySelector("svg[data-icon='eye']")).not.toBeNull();
    }
    expect(screen.getByAltText(words["validation.screenshot.alt"]).getAttribute("src")).toBe("/api/applications/1/screenshot");
  });

  it("shows no eye button for a file field with no slot", async () => {
    const review = aFormReview({
      fields: [aReviewedField({ field: 0, label: "Portfolio", type: "file", value: null, file: null, slot: null })],
    });
    const { words } = await openValidation({}, "fr", review);

    expect(screen.getByText(words["validation.field.missing_file"])).toBeTruthy();
    expect(screen.queryByRole("button", { name: words["validation.field.see_cv"] })).toBeNull();
    expect(screen.queryByRole("button", { name: words["validation.field.see_cover_letter"] })).toBeNull();
  });

  const SENT_ANSWERS: NonNullable<FormReview["answers"]> = {
    letter: null,
    questions: [{ label: "Pourquoi nous ?", answer: "J'ai organisé un quai de 40 portes." }],
    fields: [
      { group: "identity", label: "Prénom", value: "Camille", checked: null, required: true },
      { group: "situation", label: "Disponibilité", value: "mars 2027", checked: null, required: false },
      { group: "consent", label: "J'ai lu la politique de confidentialité", value: "", checked: true, required: true },
      { group: "consent", label: "Garder mon profil 2 ans", value: "", checked: false, required: false },
    ],
    notes: ["Salaire non demandé par le formulaire."],
  };
  const pdf = () => new Response(new Blob(["%PDF-1.7"], { type: "application/pdf" }));

  /** Opens a sent application from its row, beside an old-workflow row that has no such button. */
  async function openSent(review: FormReview, language: "fr" | "en", routes: Record<string, unknown>) {
    const words = wordsOf(language);
    const sent = aRow({ id: 1, offer_id: 1, title: review.title, state: "sent" });
    const old = aRow({ id: null, offer_id: 2, title: "Cariste", state: "Envoyée", origin: "old_workflow" });
    const calls = fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({ sent: [sent], in_progress: [old] }),
      "GET /api/applications/1/review": review,
      ...routes,
    });
    if (language === "en") localStorage.setItem("applai.language", "en");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    const oldRow = within((await screen.findByText("Cariste")).closest("li") as HTMLElement);
    expect(oldRow.queryByRole("button", { name: words["validation.open_sent"] })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: words["validation.open_sent"] }));
    return calls;
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows a sent application's files, then its questions, then every personal field, in %s", async (language, words) => {
    Object.assign(URL, { createObjectURL: () => "blob:http://localhost/file", revokeObjectURL: () => {} });
    const writeText = vi.fn(async () => {});
    Object.assign(navigator, { clipboard: { writeText } });
    const review = aFormReview({
      state: "sent", fields: [], problems: null, has_screenshot: false,
      sent_files: ["cv", "cover_letter"], answers: SENT_ANSWERS,
    });
    const calls = await openSent(review, language, {
      "GET /api/applications/1/files/cv": pdf, "GET /api/applications/1/files/cover_letter": pdf,
    });

    const files = await screen.findByRole("region", { name: words["validation.sent.files"] });
    const questions = screen.getByRole("region", { name: words["validation.sent.questions"] });
    const fields = screen.getByRole("region", { name: words["validation.sent.fields"] });
    const following = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(files.compareDocumentPosition(questions) & following).toBeTruthy();
    expect(questions.compareDocumentPosition(fields) & following).toBeTruthy();

    // The CV and the letter are previewed in the page, and each opens full screen.
    expect(await within(files).findByTitle(words["validation.sent.cv"])).toBeTruthy();
    expect(await within(files).findByTitle(words["validation.sent.cover_letter"])).toBeTruthy();
    expect(calls.filter((call) => call.path.startsWith("/api/applications/1/files/")).map((c) => c.path).sort())
      .toEqual(["/api/applications/1/files/cover_letter", "/api/applications/1/files/cv"]);
    const fullScreen = within(files).getAllByRole("button", { name: new RegExp(words["validation.sent.full_screen"]) });
    fireEvent.click(fullScreen[1]!);
    expect(within(await screen.findByRole("dialog")).getByTitle(words["validation.sent.cover_letter"])).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: words["validation.preview.close"] }));

    // A question shows its whole answer, and copies it.
    const question = within(questions);
    expect(question.getByRole("heading", { name: "Pourquoi nous ?" })).toBeTruthy();
    expect(question.getByText("J'ai organisé un quai de 40 portes.")).toBeTruthy();
    fireEvent.click(question.getByRole("button", { name: words["validation.sent.copy"] }));
    expect(writeText).toHaveBeenCalledWith("J'ai organisé un quai de 40 portes.");
    expect(await question.findByRole("button", { name: words["validation.sent.copied"] })).toBeTruthy();

    // Every field, under its group; a group with no field shows no heading.
    const field = within(fields);
    for (const group of ["identity", "situation", "consent"]) {
      expect(field.getByRole("heading", { name: words[`validation.sent.group.${group}` as keyof typeof words] })).toBeTruthy();
    }
    expect(field.queryByRole("heading", { name: words["validation.sent.group.links"] })).toBeNull();
    expect(within(field.getByText("Prénom").parentElement as HTMLElement).getByText("Camille")).toBeTruthy();
    expect(field.getByText("mars 2027")).toBeTruthy();
    const accepted = field.getByRole("checkbox", { name: /politique de confidentialité/ }) as HTMLInputElement;
    const refused = field.getByRole("checkbox", { name: /Garder mon profil/ }) as HTMLInputElement;
    expect([accepted.checked, accepted.disabled, refused.checked, refused.disabled]).toEqual([true, true, false, true]);
    expect(field.getAllByText(words["validation.sent.required"])).toHaveLength(1);

    // The candidate's notes are folded and said not sent.
    const notes = screen.getByText(words["validation.sent.notes"].replace("{count}", "1")).closest("details") as HTMLDetailsElement;
    expect(notes.open).toBe(false);
    expect(within(notes).getByText("Salaire non demandé par le formulaire.")).toBeTruthy();

    expect(screen.queryByRole("heading", { name: words["validation.problems.title"] })).toBeNull();
    expect(screen.queryByRole("heading", { name: words["validation.fields.title"] })).toBeNull();
    expect(document.body.textContent).not.toMatch(/\p{Extended_Pictographic}/u);
    Reflect.deleteProperty(URL, "createObjectURL");
    Reflect.deleteProperty(URL, "revokeObjectURL");
    Reflect.deleteProperty(navigator, "clipboard");
  });

  it("shows a letter pasted in the form as text, and no section with nothing in it", async () => {
    Object.assign(URL, { createObjectURL: () => "blob:http://localhost/file", revokeObjectURL: () => {} });
    const letter = "Madame, Monsieur,\n\nJ'ai organisé un quai de 40 portes.";
    const words = fr;
    const calls = await openSent(aFormReview({
      state: "sent", fields: [], problems: null, has_screenshot: false, sent_files: ["cv"],
      answers: { ...SENT_ANSWERS, letter, questions: [], notes: [] },
    }), "fr", { "GET /api/applications/1/files/cv": pdf });

    const files = within(await screen.findByRole("region", { name: words["validation.sent.files"] }));
    expect(files.getByText("Madame, Monsieur,")).toBeTruthy();
    expect(files.queryByTitle(words["validation.sent.cover_letter"])).toBeNull();
    expect(files.getAllByRole("button", { name: new RegExp(words["validation.sent.full_screen"]) })).toHaveLength(1);
    expect(calls.some((call) => call.path === "/api/applications/1/files/cover_letter")).toBe(false);
    expect(screen.queryByRole("region", { name: words["validation.sent.questions"] })).toBeNull();
    expect(screen.queryByText(words["validation.sent.notes"].replace("{count}", "0"))).toBeNull();
    Reflect.deleteProperty(URL, "createObjectURL");
    Reflect.deleteProperty(URL, "revokeObjectURL");
  });

  it("shows no sent section when nothing was kept", async () => {
    const { words } = await openValidation({}, "fr", aFormReview({ state: "validated" }));
    expect(screen.queryByRole("region", { name: words["validation.sent.files"] })).toBeNull();
    expect(screen.queryByRole("region", { name: words["validation.sent.fields"] })).toBeNull();
  });

  describe("PDF dialog", () => {
    const review = aFormReview({
      fields: [aReviewedField({ field: 2, label: "CV", type: "file", value: null, file: "cv-camille.pdf", slot: "cv" })],
    });
    const FILE = "GET /api/applications/1/files/cv";
    const pdf = () => new Response(new Blob(["%PDF-1.7"], { type: "application/pdf" }));
    const missing = () => new Response("No cv file.", { status: 404 });

    // jsdom has no object URLs: the browser's part is faked, the API's is not.
    beforeEach(() => {
      Object.assign(URL, { createObjectURL: () => "blob:http://localhost/cv", revokeObjectURL: () => {} });
    });
    afterEach(() => {
      Reflect.deleteProperty(URL, "createObjectURL");
      Reflect.deleteProperty(URL, "revokeObjectURL");
    });

    async function openDialog(file: () => Response) {
      const { calls } = await openValidation({ [FILE]: file }, "fr", review);
      const eye = screen.getByRole("button", { name: fr["validation.field.see_cv"] });
      fireEvent.click(eye);
      return { calls, eye };
    }
    const fileCalls = (calls: { path: string }[]) => calls.filter((c) => c.path === "/api/applications/1/files/cv");

    it("shows the PDF in a dialog titled with the file's name, fetched once", async () => {
      const { calls } = await openDialog(pdf);

      const dialog = await screen.findByRole("dialog", { name: "cv-camille.pdf" });
      const frame = await within(dialog).findByTitle("cv-camille.pdf");
      expect(frame.tagName).toBe("IFRAME");
      expect(frame.getAttribute("src")).toBe("blob:http://localhost/cv");
      expect(fileCalls(calls)).toHaveLength(1);
    });

    it.each([
      ["Escape", () => fireEvent.keyDown(document, { key: "Escape" })],
      ["the close button", () => fireEvent.click(screen.getByRole("button", { name: fr["validation.preview.close"] }))],
      ["a click outside", () => fireEvent.click(screen.getByTestId("pdf-backdrop"))],
    ])("closes with %s and gives the focus back to the eye", async (_name, close) => {
      const { eye } = await openDialog(pdf);
      await screen.findByTitle("cv-camille.pdf");

      fireEvent.click(screen.getByRole("dialog"));
      expect(screen.queryByRole("dialog")).not.toBeNull();
      close();

      expect(screen.queryByRole("dialog")).toBeNull();
      expect(document.activeElement).toBe(eye);
    });

    it("shows the error instead of an empty frame when the file is missing, and a retry fetches again", async () => {
      let answer = missing;
      const { calls, eye } = await openDialog(() => answer());

      const dialog = await screen.findByRole("dialog", { name: "cv-camille.pdf" });
      expect((await within(dialog).findByRole("alert")).textContent).toBe(fr["validation.preview.error"]);
      expect(within(dialog).queryByTitle("cv-camille.pdf")).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: fr["validation.preview.close"] }));
      answer = pdf;
      fireEvent.click(eye);

      expect(await screen.findByTitle("cv-camille.pdf")).toBeTruthy();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(fileCalls(calls)).toHaveLength(2);
    });
  });

  it("shows clean message when no problem, omits screenshot when absent, and alerts on load error", async () => {
    const { words } = await openValidation({}, "fr", aFormReview({ problems: [], has_screenshot: false, form_url: null }));
    expect(screen.getByText(words["validation.problems.none"])).toBeTruthy();
    expect(screen.queryByAltText(words["validation.screenshot.alt"])).toBeNull();
    expect(screen.queryByRole("link", { name: words["applications.form"] })).toBeNull();

    vi.unstubAllGlobals();
    fakeApi({ ...reviewRoutes(), ...applicationsRoutes({ waiting: [aRow({ state: "reviewed" })] }) });
    fireEvent.click(screen.getByRole("button", { name: words["correct.back"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["validation.open"] }));
    expect((await screen.findByRole("alert")).textContent).toBe(fr["validation.error"]);
  });

  it.each(["fr", "en"] as const)("checks, validates and authorizes in one click, then marks sent and reloads dashboard in %s", async (language) => {
    expect(fr["validation.all_good"]).toBe("Tout est bon, envoyer");
    let board = applicationsRoutes({ waiting: [aRow({ state: "reviewed" })] });
    const review = aFormReview({ form_url: null });
    const { calls, words } = await openValidation({
      "GET /api/applications": () => board["GET /api/applications"],
      "POST /api/applications/1/validate-and-authorize": new Response(null, { status: 204 }),
      "POST /api/applications/1/sent": () => {
        board = applicationsRoutes({ sent: [aRow({ state: "sent" })] });
        return new Response(null, { status: 204 });
      },
    }, language, review);

    fireEvent.click(screen.getByRole("checkbox", { name: /Téléphone/ }));
    fireEvent.click(screen.getByRole("button", { name: words["validation.all_good"] }));
    const authorized = await screen.findByRole("button", { name: words["validation.send_authorized"] }) as HTMLButtonElement;
    expect(authorized.disabled).toBe(true);
    expect(screen.getByText(words["applications.state.validated"])).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toEqual([{
      method: "POST", path: "/api/applications/1/validate-and-authorize",
      body: { state: "reviewed", corrected_fields: ["Téléphone"] },
    }]);
    expect(screen.queryByRole("button", { name: /submit|soumett/i })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: words["validation.mark_sent"] }));
    expect(await screen.findByText(words["applications.state.sent"])).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual([
      "/api/applications/1/validate-and-authorize", "/api/applications/1/sent",
    ]);
  });

  it.each(["fr", "en"] as const)("says in %s why the one click is refused, and nothing moves on the screen", async (language) => {
    const refused = { detail: "validation_blocking" };
    const { calls, words } = await openValidation({
      "POST /api/applications/1/validate-and-authorize": Response.json(refused, { status: 409 }),
    }, language, aFormReview({ problems: [{ severity: "blocking", field: "CV", message: "Hors sujet." }] }));

    fireEvent.click(screen.getByRole("button", { name: words["validation.all_good"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(words["message.validation_blocking"]);
    expect(screen.getByText(words["applications.state.reviewed"])).toBeTruthy();
    expect(screen.queryByRole("button", { name: words["validation.send_authorized"] })).toBeNull();
    expect((screen.getByRole("button", { name: words["validation.all_good"] }) as HTMLButtonElement).disabled).toBe(false);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("loads the application again when the one click finds it moved since the screen opened", async () => {
    let reloads = 0;
    const moved = aFormReview({ state: "validated", send_authorized: true });
    await openValidation({
      "GET /api/applications/1/review": () => (reloads++ === 0 ? aFormReview() : moved),
      "POST /api/applications/1/validate-and-authorize": Response.json({ detail: "validation_stale" }, { status: 409 }),
    });

    fireEvent.click(screen.getByRole("button", { name: fr["validation.all_good"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["message.validation_stale"]);
    expect(await screen.findByRole("button", { name: fr["validation.send_authorized"] })).toBeTruthy();
  });

  it("shows the whole of a 250-word answer beside its field, with nothing to open", async () => {
    const words = Array.from({ length: 250 }, (_, i) => (i % 10 === 0 ? "Example Foods" : `mot${i}`));
    const answer = `Camille Martin : ${words.join(" ")}.`;
    const field = aReviewedField({ label: "Pourquoi Example Foods ?", type: "textarea", value: answer });
    await openValidation({}, "fr", aFormReview({ title: "Analyste données", company: "Example Foods", fields: [field] }));

    expect(screen.getByText(answer)).toBeTruthy();
  });

  it("shows « Tout est bon, envoyer » instead of the three old buttons in each state before the send", async () => {
    const cases = [
      [aFormReview({ state: "reviewed" }), "validation.all_good"],
      [aFormReview({ state: "form_checked" }), "validation.all_good"],
      [aFormReview({ state: "validated" }), "validation.all_good"],
      [aFormReview({ state: "validated", send_authorized: true }), "validation.send_authorized"],
      [aFormReview({ state: "validated", fill_again: true }), null],
    ] as const;
    for (const [review, shown] of cases) {
      const { words } = await openValidation({}, "fr", review);
      for (const name of ["validation.all_good", "validation.send_authorized"] as const) {
        expect(screen.queryAllByRole("button", { name: words[name] })).toHaveLength(name === shown ? 1 : 0);
      }
      for (const old of ["Formulaire vérifié", "Valider la candidature", "Autoriser ApplAI à envoyer"]) {
        expect(screen.queryByRole("button", { name: old })).toBeNull();
      }
      cleanup(); vi.unstubAllGlobals();
    }
  });

  it.each(["fr", "en"] as const)("says the offer is closed and drops it with Offer closed preselected in %s", async (language) => {
    const { calls, words } = await openValidation({
      "POST /api/applications/1/drop": () => new Response(null, { status: 204 }),
    }, language, aFormReview({ state: "validated", offer_closed: true }));

    expect(screen.getByText(words["applications.offer_closed"])).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: words["validation.drop"] }));
    fireEvent.click(screen.getByRole("button", { name: words["decline.save"] }));

    await waitFor(() => expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{ reasons: ["offer_closed"] }]));
  });

  it.each(["fr", "en"] as const)("asks why in the drop panel, returns to dashboard, and handles action failure in %s", async (language) => {
    let board = applicationsRoutes({ waiting: [aRow({ state: "validated" })] });
    let failOnce = true;
    const { calls, words } = await openValidation({
      "GET /api/applications": () => board["GET /api/applications"],
      "POST /api/applications/1/drop": () => {
        if (failOnce) { failOnce = false; return new Response("conflict", { status: 409 }); }
        board = applicationsRoutes({ dropped: [aRow({ state: "dropped" })] });
        return new Response(null, { status: 204 });
      },
    }, language, aFormReview({ state: "validated" }));

    fireEvent.click(screen.getByRole("button", { name: words["validation.drop"] }));
    fireEvent.click(screen.getByRole("button", { name: words["decline.cancel"] }));
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: words["validation.drop"] }));
    expect(screen.getByText(words["drop.title"])).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: new RegExp(words["reason.offer_closed"]) }));
    fireEvent.click(screen.getByRole("button", { name: words["decline.save"] }));
    expect((await screen.findByRole("alert")).textContent).toBe(words["validation.action_failed"]);

    fireEvent.click(screen.getByRole("button", { name: words["decline.save"] }));
    expect(await screen.findByText(words["applications.state.dropped"])).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([
      { reasons: ["offer_closed"] },
      { reasons: ["offer_closed"] },
    ]);
  });

  it.each(["fr", "en"] as const)("shows the CV warning of the application in %s", async (language) => {
    const review = aFormReview({ cv_warning: "cv_no_photo_file:cv/photo.jpg" });
    const { words } = await openValidation({}, language, review);

    const warning = words["message.cv_no_photo_file"].replace("{detail}", "cv/photo.jpg");
    expect(screen.getByRole("alert").textContent).toBe(words["validation.cv_warning"].replace("{warning}", warning));
  });

  it.each(["fr", "en"] as const)("lists the choices made with what each rests on, and the choice fields left blank, in %s", async (language) => {
    expect([fr["validation.choices.title"], fr["validation.choices.blank"]]).toEqual(["Choix faits", "Laissé vide"]);
    const review = aFormReview({
      choices: [
        { field: 3, label: "Contrat souhaité", options: ["CDI"], rests_on: "offer.contract_type", text: "permanent" },
        { field: 4, label: "Où avez-vous vu l’offre ?", options: ["JobTeaser"], rests_on: "offer.source", text: "JobTeaser" },
        { field: 5, label: "Langues", options: ["Français", "Anglais"], rests_on: "F7", text: "Parle anglais couramment." },
        { field: 6, label: "Télétravail", options: null, rests_on: null, text: null },
        { field: 7, label: "Région", options: ["Rhône"], rests_on: "city", text: "Lyon" },
        { field: 8, label: "Disponibilité", options: ["Immédiate"], rests_on: "base_answers", text: "{\"availability\": {}}" },
      ],
    });
    const { words } = await openValidation({}, language, review);

    const made = screen.getByRole("region", { name: words["validation.choices.title"] });
    const picks = within(within(made).getAllByRole("list")[0] as HTMLElement).getAllByRole("listitem");
    expect(picks.map((item) => item.textContent)).toEqual([
      `Contrat souhaitéCDI${words["validation.choices.contract"].replace("{contract}", words["contract.permanent"])}`,
      `Où avez-vous vu l’offre ?JobTeaser${words["validation.choices.source"].replace("{source}", "JobTeaser")}`,
      `LanguesFrançais, Anglais${words["validation.choices.fact"].replace("{id}", "F7").replace("{text}", "Parle anglais couramment.")}`,
      `RégionRhône${words["validation.choices.city"].replace("{city}", "Lyon")}`,
      `DisponibilitéImmédiate${words["validation.choices.base_answers"]}`, // its text, JSON, is not shown
    ]);
    const blank = within(made).getByRole("list", { name: words["validation.choices.blank"] });
    expect(within(blank).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["Télétravail"]);
  });

  it("shows no list of choices for an application filled before the form_filler picked them", async () => {
    await openValidation({}, "fr", aFormReview({ choices: null }));

    expect(screen.queryByRole("region", { name: fr["validation.choices.title"] })).toBeNull();
    expect(screen.queryByText(fr["validation.choices.blank"])).toBeNull();
  });

  it.each(["fr", "en"] as const)("words the code's own problem and shows free text as it is, in %s", async (language) => {
    const review = aFormReview({
      review_error: "agent review failed: timeout",
      problems: [{ severity: "blocking", field: "CV", message: "required_empty" }],
    });
    const { words } = await openValidation({}, language, review);

    expect(screen.getByText(words["message.required_empty"])).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toBe(
      words["validation.review_error"].replace("{error}", "agent review failed: timeout"),
    );
  });

  it.each(["fr", "en"] as const)("offers to run the review again beside its error only when a refill's review failed, in %s", async (language) => {
    expect(fr["validation.review_retry"]).toBe("Relancer la vérification");
    const failed = { state: "reviewed", problems: null, review_error: "agent review failed: timeout" };
    const cases = [
      [aFormReview(failed), true],
      [aFormReview({ ...failed, problems: [] }), false],
      [aFormReview({ ...failed, state: "form_checked" }), false],
      [aFormReview({ ...failed, review_error: null }), false],
    ] as const;
    for (const [review, shown] of cases) {
      const { words } = await openValidation({}, language, review);
      expect(screen.queryAllByRole("button", { name: words["validation.review_retry"] })).toHaveLength(shown ? 1 : 0);
      cleanup(); vi.unstubAllGlobals();
    }
  });

  it("runs the review again, and a failed ask or a second failure leaves the button for another try", async () => {
    const failed = aFormReview({ state: "reviewed", problems: null, review_error: "agent review failed: timeout" });
    const reviewed = aFormReview({ state: "reviewed", problems: [{ severity: "warning", field: "CV", message: "New problem." }] });
    let refuse = true;
    let reloads = 0;
    const { calls, words } = await openValidation({
      "POST /api/applications/1/review": () => (refuse ? new Response("conflict", { status: 409 }) : new Response(null, { status: 202 })),
      "GET /api/applications/1/review": () => (reloads++ === 0 ? failed : reviewed),
    }, "en", failed);
    const retry = () => fireEvent.click(screen.getByRole("button", { name: words["validation.review_retry"] }));

    retry();
    await screen.findByText(words["validation.action_failed"]);
    expect(screen.getByRole("button", { name: words["validation.review_retry"] })).toBeTruthy();

    refuse = false;
    retry();
    await screen.findByText("New problem.", {}, { timeout: 5000 });
    expect(screen.queryByRole("button", { name: words["validation.review_retry"] })).toBeNull();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual([
      "/api/applications/1/review", "/api/applications/1/review",
    ]);
  }, 10000);

  it.each(["fr", "en"] as const)("says in a sentence of its own that filling stopped as its tab could not be locked, in %s", async (language) => {
    const { words } = await openValidation({}, language, aFormReview({ state: "reviewed", fill_error: "fill_lock_failed" }));

    expect(screen.getByRole("alert").textContent).toBe(words["message.fill_lock_failed"]);
  });

  it.each(["fr", "en"] as const)("fills a form again in a new tab after a failed fill again, in %s",async (language) => {
    const review = aFormReview({ state: "validated", send_authorized: true, fill_error: "fill_again_not_loaded" });
    const { calls, words } = await openValidation({
      "POST /api/applications/1/fill-again": new Response(null, { status: 204 }),
    }, language, review);

    expect(screen.getByRole("alert").textContent).toBe(
      words["validation.fill_error"].replace("{error}", words["message.fill_again_not_loaded"]),
    );
    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));

    const asked = await screen.findByRole("button", { name: words["validation.resume_asked"] }) as HTMLButtonElement;
    expect(asked.disabled).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
    for (const name of ["validation.all_good", "validation.send_authorized"] as const) {
      expect(screen.queryByRole("button", { name: words[name] })).toBeNull();
    }
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/fill-again", body: undefined },
    ]);
  });

  it("wakes the extension once the fill again is asked, with a message that carries nothing", async () => {
    const wake = vi.spyOn(window, "postMessage");
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": new Response(null, { status: 204 }),
    }, "en", aFormReview({ state: "validated" }));
    expect(wake).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));
    await screen.findByRole("button", { name: words["validation.resume_asked"] });

    expect(wake.mock.calls).toEqual([[{ type: "applai-wake" }, window.location.origin]]);
    wake.mockRestore();
  });

  it("wakes nothing when ApplAI refuses the fill again, and the retry asks again", async () => {
    const wake = vi.spyOn(window, "postMessage");
    let refuse = true;
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": () => (refuse ? new Response("conflict", { status: 409 }) : new Response(null, { status: 204 })),
    }, "en", aFormReview({ state: "validated" }));
    const ask = () => fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));

    ask();
    await screen.findByText(words["validation.action_failed"]);
    expect(wake).not.toHaveBeenCalled();

    refuse = false;
    ask();
    await screen.findByRole("button", { name: words["validation.resume_asked"] });
    expect(wake).toHaveBeenCalledTimes(1);
    wake.mockRestore();
  });

  it("loads the review again while a fill again waits and shows its failure", async () => {
    const asked = aFormReview({ state: "validated" });
    const failed = aFormReview({ state: "validated", fill_error: "fill_again_not_loaded" });
    let reloads = 0;
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": new Response(null, { status: 204 }),
      "GET /api/applications/1/review": () => (reloads++ === 0 ? asked : failed),
    }, "en", asked);

    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));
    await screen.findByRole("button", { name: words["validation.resume_asked"] });

    const alert = await screen.findByRole("alert", {}, { timeout: 5000 });
    expect(alert.textContent).toBe(
      words["validation.fill_error"].replace("{error}", words["message.fill_again_not_loaded"]),
    );
    const again = screen.getByRole("button", { name: words["validation.resume"] }) as HTMLButtonElement;
    expect(again.disabled).toBe(false);
  }, 10000);

  it("shows the new tab's fields and screenshot after a fill again", async () => {
    const asked = aFormReview({ state: "validated" });
    const filled = aFormReview({ state: "validated", fields: [aReviewedField({ label: "First name", value: "Camille Refilled" })] });
    let reloads = 0;
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": new Response(null, { status: 204 }),
      "GET /api/applications/1/review": () => (reloads++ === 0 ? asked : filled),
    }, "en", asked);
    const image = () => screen.getByAltText(words["validation.screenshot.alt"]).getAttribute("src");
    const before = image();

    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));
    await screen.findByRole("button", { name: words["validation.resume_asked"] });

    await screen.findByText("Camille Refilled", {}, { timeout: 5000 });
    expect(screen.getByRole("button", { name: words["validation.resume"] })).toBeTruthy();
    expect(image()).not.toBe(before);
    expect(image()?.startsWith("/api/applications/1/screenshot?")).toBe(true);
  }, 10000);

  it("keeps loading the review after a fill again until the new form's problems arrive", async () => {
    const asked = aFormReview({ state: "validated", problems: [{ severity: "warning", field: "CV", message: "Old problem." }] });
    const reviewing = aFormReview({ state: "reviewed", problems: null });
    const reviewed = aFormReview({ state: "reviewed", problems: [{ severity: "blocking", field: "CV", message: "New problem." }] });
    let reloads = 0;
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": new Response(null, { status: 204 }),
      "GET /api/applications/1/review": () => [asked, reviewing][reloads++] ?? reviewed,
    }, "en", asked);
    expect(screen.getByText("Old problem.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));
    await screen.findByRole("button", { name: words["validation.resume_asked"] });

    await screen.findByText("New problem.", {}, { timeout: 8000 });
    expect(screen.queryByText("Old problem.")).toBeNull();
    expect(screen.getByRole("button", { name: words["validation.all_good"] })).toBeTruthy();
  }, 15000);

  it("shows one « Reprendre la candidature » button in every state with a filled form, and no other way back to it", async () => {
    expect(fr["validation.resume"]).toBe("Reprendre la candidature");
    for (const state of ["reviewed", "form_checked", "validated"]) {
      const { words } = await openValidation({}, "fr", aFormReview({ state }));
      expect(screen.getAllByRole("button", { name: words["validation.resume"] })).toHaveLength(1);
      expect(screen.queryByText("Ouvrir le formulaire")).toBeNull();
      expect(screen.queryByText("Remplir à nouveau")).toBeNull();
      cleanup(); vi.unstubAllGlobals();
    }
  });

  it.each([
    ["once filled", {}],
    ["after a failed fill again, which keeps its ask", { fill_again: true, fill_error: "fill_agent_chrome" }],
  ])("asks to fill again a form filled in Chrome with « Reprendre la candidature », %s", async (_, failed) => {
    const { calls, words } = await openValidation({
      "POST /api/applications/1/fill-again": new Response(null, { status: 204 }),
    }, "fr", aFormReview({ state: "reviewed", filled_in_chrome: true, ...failed }));

    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));

    await screen.findByRole("button", { name: words["validation.resume_asked"] });
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/fill-again", body: undefined },
    ]);
  });

  it("keeps the other buttons of a validated application beside « Reprendre la candidature »", async () => {
    const { words } = await openValidation({}, "fr", aFormReview({ state: "validated" }));

    for (const name of ["validation.all_good", "validation.mark_sent", "validation.drop"] as const) {
      expect(screen.getByRole("button", { name: words[name] })).toBeTruthy();
    }
  });

  it.each(["fr", "en"] as const)("shows that the fields changed in Chrome could not be read before the send, in %s", async (language) => {
    await openSent(aFormReview({ state: "sent", send_read_error: "send_not_read" }), language, {});

    expect((await screen.findByRole("note")).textContent).toBe(wordsOf(language)["message.send_not_read"]);
  });

  it.each(["fr", "en"] as const)("shows send_error alert and authorizes ApplAI to send again in %s", async (language) => {
    const review = aFormReview({ state: "validated", send_error: "send_no_tab" });
    const { calls, words } = await openValidation({
      "POST /api/applications/1/validate-and-authorize": new Response(null, { status: 204 }),
    }, language, review);

    expect(screen.getByRole("alert").textContent).toContain(words["message.send_no_tab"]);
    const authorizeBtn = screen.getByRole("button", { name: words["validation.all_good"] }) as HTMLButtonElement;
    expect(authorizeBtn.disabled).toBe(false);

    fireEvent.click(authorizeBtn);
    const authorizedBtn = await screen.findByRole("button", { name: words["validation.send_authorized"] }) as HTMLButtonElement;
    expect(authorizedBtn.disabled).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/1/validate-and-authorize", body: { state: "validated" } },
    ]);
  });
});
