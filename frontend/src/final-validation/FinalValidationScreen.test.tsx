import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { FormReview } from "../api";
import { aDraft, aFormReview, aReviewedField, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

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
        aReviewedField({ field: 2, label: "CV", type: "file", value: null, file: ["cv-camille.pdf"], slots: ["cv"] }),
        aReviewedField({ field: 3, label: "Lettre", type: "file", value: null, file: [], slots: ["cover_letter"] }),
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

  it("lists both files of a field taking several, with an eye button for each", async () => {
    const both = ["CV_Camille_Martin.pdf", "Lettre_de_motivation_Camille_Martin.pdf"];
    const review = aFormReview({
      fields: [aReviewedField({ field: 0, label: "Déposer des fichiers", type: "file", value: null, file: both, slots: ["cv", "cover_letter"] })],
    });
    const { words } = await openValidation({}, "fr", review);

    expect(screen.getByText(both.join(", "))).toBeTruthy();
    for (const name of [words["validation.field.see_cv"], words["validation.field.see_cover_letter"]]) {
      expect(screen.getByRole("button", { name })).toBeTruthy();
    }
  });

  it("shows no eye button for a file field with no slot", async () => {
    const review = aFormReview({
      fields: [aReviewedField({ field: 0, label: "Portfolio", type: "file", value: null, file: [], slots: [] })],
    });
    const { words } = await openValidation({}, "fr", review);

    expect(screen.getByText(words["validation.field.missing_file"])).toBeTruthy();
    expect(screen.queryByRole("button", { name: words["validation.field.see_cv"] })).toBeNull();
    expect(screen.queryByRole("button", { name: words["validation.field.see_cover_letter"] })).toBeNull();
  });

  it("says why a file field is empty when the review gives a reason", async () => {
    const why = "Pas de photo : cv/photo.jpg est absent.";
    const review = aFormReview({
      fields: [aReviewedField({ field: 0, label: "Photo", type: "file", value: null, file: [], unfilled: why })],
    });
    const { words } = await openValidation({}, "fr", review);

    expect(screen.getByText(why)).toBeTruthy();
    expect(screen.queryByText(words["validation.field.missing_file"])).toBeNull();
  });

  describe("PDF dialog", () => {
    const review = aFormReview({
      fields: [aReviewedField({ field: 2, label: "CV", type: "file", value: null, file: ["cv-camille.pdf"], slots: ["cv"] })],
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
    fireEvent.click(await screen.findByRole("button", { name: `${words["applications.toggle.sent"]} 1` }));
    expect(within(screen.getByRole("listitem")).getByRole("button", { name: "Chef de quai" })).toBeTruthy();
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
      for (const old of ["Formulaire vérifié", "Valider la candidature", "Autoriser applAI à envoyer"]) {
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
    fireEvent.click(await screen.findByRole("button", { name: `${words["applications.toggle.ended"]} 1` }));
    expect(screen.getByRole("region", { name: words["applications.group.dropped"].replace("{n}", "1") })).toBeTruthy();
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

  it.each(["fr", "en"] as const)("shows the whole warning of a CV left untailored and its failed checks in %s", async (language) => {
    const review = aFormReview({
      cv_warning: "cv_untailored: cv_changes_stale",
      fill_error: "cv_checks_failed:cv_fr.yaml: cv_pages:2; cv_title_lines:2; cv_dashes:1",
    });
    const { words } = await openValidation({}, language, review);

    const warning = words["message.cv_untailored"].replace("{reason}", words["message.cv_changes_stale"]);
    const checks = [
      words["message.cv_pages"].replace("{detail}", "2"),
      words["message.cv_title_lines"].replace("{detail}", "2"),
      words["message.cv_dashes"].replace("{detail}", "1"),
    ].join(" ");
    const failed = words["message.cv_checks_failed"].replace("{detail}", "cv_fr.yaml").replace("{reason}", checks);
    expect(screen.getAllByRole("alert").map((alert) => alert.textContent)).toEqual(expect.arrayContaining([
      words["validation.cv_warning"].replace("{warning}", warning),
      words["validation.fill_error"].replace("{error}", failed),
    ]));
  });

  it.each(["fr", "en"] as const)("shows a detail or reason holding $', $& and $$ as written in %s", async (language) => {
    const [detail, reason] = ["cv $' $& $$.yaml", "quais $$ $& $' lus"];
    const review = aFormReview({ cv_warning: `cv_no_photo_file:${detail}`, fill_error: `cv_checks_failed:${detail}:${reason}` });
    const { words } = await openValidation({}, language, review);

    const warning = words["message.cv_no_photo_file"].replace("{detail}", () => detail);
    const failed = words["message.cv_checks_failed"].replace("{detail}", () => detail).replace("{reason}", () => reason);
    expect(screen.getAllByRole("alert").map((alert) => alert.textContent)).toEqual(expect.arrayContaining([
      words["validation.cv_warning"].replace("{warning}", () => warning),
      words["validation.fill_error"].replace("{error}", () => failed),
    ]));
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
        { field: 9, label: "Statut", options: ["Salarié"], rests_on: "candidate", text: null }, // answered, then sent
        { field: 10, label: "Déjà travaillé chez Acme ?", options: ["Non"], rests_on: "employers", text: "[\"Globex\"]" },
      ].map((choice) => ({ ...choice, asked: null })),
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
      `StatutSalarié${words["validation.choices.candidate"]}`,
      `Déjà travaillé chez Acme ?Non${words["validation.choices.employers"]}`,
    ]);
    const blank = within(made).getByRole("list", { name: words["validation.choices.blank"] });
    expect(within(blank).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["Télétravail"]);
  });

  it.each(["fr", "en"] as const)("asks a required choice left blank with its own options and saves the answer, in %s", async (language) => {
    const asked = { field: 3, label: "Un outil d’IA assiste le recruteur", options: null, rests_on: null, text: null, asked: ["J’accepte", "Je refuse"] };
    let review = aFormReview({ choices: [asked] });
    const { calls, words } = await openValidation({
      "GET /api/applications/1/review": () => review,
      "POST /api/applications/1/choices/3": () => {
        review = aFormReview({ choices: [{ ...asked, options: ["Je refuse"], rests_on: "candidate" }] });
        return new Response(null, { status: 204 });
      },
    }, language, review);

    const question = screen.getByRole("group", { name: asked.label });
    expect(within(question).getAllByRole("radio").map((radio) => radio.parentElement?.textContent)).toEqual(asked.asked);
    fireEvent.click(within(question).getByRole("radio", { name: "Je refuse" }));
    fireEvent.click(within(question).getByRole("button", { name: words["validation.choices.answer"] }));

    await screen.findByText(words["validation.choices.answered"]);
    expect(calls).toContainEqual({ method: "POST", path: "/api/applications/1/choices/3", body: { options: ["Je refuse"] } });
    expect((within(question).getByRole("radio", { name: "Je refuse" }) as HTMLInputElement).checked).toBe(true);
  });

  it("says so when an answer is refused, and keeps the question", async () => {
    const asked = { field: 3, label: "Comment nous avez-vous connus ?", options: null, rests_on: null, text: null, asked: ["Salon", "Site carrière"] };
    const refused = new Response(JSON.stringify({ detail: "off options" }), { status: 422 });
    await openValidation({ "POST /api/applications/1/choices/3": refused }, "fr", aFormReview({ choices: [asked] }));
    const question = screen.getByRole("group", { name: asked.label });
    fireEvent.click(within(question).getByRole("radio", { name: "Salon" }));
    fireEvent.click(within(question).getByRole("button", { name: fr["validation.choices.answer"] }));

    expect((await within(question).findByRole("alert")).textContent).toBe(fr["validation.choices.answer_failed"]);
    expect(screen.queryByText(fr["validation.choices.answered"])).toBeNull();
  });

  it.each(["fr", "en"] as const)("asks a required street no source fills and saves the answer, in %s", async (language) => {
    const street = aReviewedField({ field: 1, label: "Street Name and Type", type: "text", value: null, asked: true });
    const { calls, words } = await openValidation({
      "POST /api/applications/1/street": new Response(null, { status: 204 }),
    }, language, aFormReview({ fields: [aReviewedField(), street] }));

    const input = screen.getByLabelText("Street Name and Type");
    const save = screen.getByRole("button", { name: words["validation.street.answer"] });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(input, { target: { value: "12 rue de l’Exemple" } });
    fireEvent.click(save);

    await screen.findByText(words["validation.street.answered"]);
    expect(calls).toContainEqual({ method: "POST", path: "/api/applications/1/street", body: { value: "12 rue de l’Exemple" } });
  });

  it("says so when the street is refused, and keeps the question", async () => {
    const street = aReviewedField({ field: 1, label: "Street Name and Type", type: "text", value: null, asked: true });
    const refused = new Response(JSON.stringify({ detail: "No street is asked." }), { status: 409 });
    await openValidation({ "POST /api/applications/1/street": refused }, "fr", aFormReview({ fields: [aReviewedField(), street] }));
    fireEvent.change(screen.getByLabelText("Street Name and Type"), { target: { value: "12 rue de l’Exemple" } });
    fireEvent.click(screen.getByRole("button", { name: fr["validation.street.answer"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["validation.street.answer_failed"]);
    expect(screen.queryByText(fr["validation.street.answered"])).toBeNull();
    expect(screen.getByLabelText("Street Name and Type")).toBeTruthy();
  });

  it("shows no street question when no field is asked", async () => {
    await openValidation({}, "fr", aFormReview());

    expect(screen.queryByText(fr["validation.street.title"])).toBeNull();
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

  it.each(["fr", "en"] as const)("says that applAI no longer has the tab of a filled form, and names the button that fills it again, in %s", async (language) => {
    for (const state of ["filled", "reviewed", "form_checked", "validated"] as const) {
      // A filled form has no button on the board: its screen opens on it once reviewed.
      const review = aFormReview({ state: "reviewed", fill_error: "fill_lock_failed" });
      const { words } = await openValidation({ "GET /api/applications/1/review": { ...review, state } }, language, review);

      const alert = screen.getByRole("alert").textContent;
      expect(alert).toBe(words["validation.tab_lost"]);
      expect(alert).toContain(words["validation.resume"]);
      expect(screen.getByRole("button", { name: words["validation.resume"] })).toBeTruthy();
      cleanup();
    }
  });

  it.each(["fr", "en"] as const)("sends the candidate back to the offer's page for a copilot application, whose tab applAI cannot open, in %s", async (language) => {
    const { words } = await openValidation({}, language, aFormReview({ copilot_tab_closed: true, fill_error: "fill_lock_failed" }));

    expect(screen.getByRole("alert").textContent).toBe(words["validation.tab_lost_copilot"]);
    expect(screen.queryByRole("button", { name: words["validation.resume"] })).toBeNull(); // always refused (409)
  });

  it.each([["sent", false], ["dropped", false], ["sent", true]] as const)("says nothing of the lost tab of a %s application (copilot tab closed: %s)", async (state, copilot_tab_closed) => {
    const review = aFormReview({ state: "reviewed", copilot_tab_closed, fill_error: "fill_lock_failed" });
    await openValidation({ "GET /api/applications/1/review": { ...review, state } }, "fr", review);

    expect(screen.queryByRole("alert")).toBeNull();
  });

  describe("a question that opens under the buttons", () => {
    const scrolled: Element[] = [];
    beforeEach(() => {
      scrolled.length = 0;
      Element.prototype.scrollIntoView = function (this: Element) { scrolled.push(this); };
    });
    afterEach(() => { delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView; });

    it.each([
      ["validation.reopen", "validation.reopen_confirm"],
      ["validation.drop", "decline.cancel"],
    ] as const)("%s scrolls it into view, once", async (opens, shown) => {
      await openValidation({}, "fr", aFormReview({ state: "reviewed" }));
      expect(scrolled).toHaveLength(0);

      fireEvent.click(screen.getByRole("button", { name: fr[opens] }));

      expect(scrolled).toHaveLength(1);
      expect(within(scrolled[0] as HTMLElement).getByRole("button", { name: fr[shown] })).toBeTruthy();
    });
  });

  it.each(["fr", "en"] as const)("fills a form again in a new tab after a failed fill again, in %s", async (language) => {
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

  it.each(["fr", "en"] as const)("says in %s that the tab closed since the screen opened, when it refuses the fill again", async (language) => {
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": Response.json({ detail: "refused_tab_closed" }, { status: 409 }),
    }, language, aFormReview({ state: "validated" }));
    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));

    expect(await screen.findByText(words["message.refused_tab_closed"])).toBeTruthy();
  });

  it("opens the panel before the fill again is asked, then wakes the extension, with messages that carry nothing", async () => {
    const order: string[] = [];
    const wake = vi.spyOn(window, "postMessage").mockImplementation((message: { type: string }) => void order.push(message.type));
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": () => (order.push("request"), new Response(null, { status: 204 })),
    }, "en", aFormReview({ state: "validated" }));
    expect(wake).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));
    await screen.findByRole("button", { name: words["validation.resume_asked"] });

    expect(order).toEqual(["applai-panel", "request", "applai-wake"]);
    expect(wake.mock.calls).toEqual([
      [{ type: "applai-panel" }, window.location.origin], [{ type: "applai-wake" }, window.location.origin]]);
    wake.mockRestore();
  });

  it("wakes nothing when applAI refuses the fill again, and the retry asks again", async () => {
    const wake = vi.spyOn(window, "postMessage");
    let refuse = true;
    const { words } = await openValidation({
      "POST /api/applications/1/fill-again": () => (refuse ? new Response("conflict", { status: 409 }) : new Response(null, { status: 204 })),
    }, "en", aFormReview({ state: "validated" }));
    const ask = () => fireEvent.click(screen.getByRole("button", { name: words["validation.resume"] }));

    const posted = () => wake.mock.calls.map(([message]) => (message as { type: string }).type);
    ask();
    await screen.findByText(words["validation.action_failed"]);
    expect(posted()).toEqual(["applai-panel"]); // the panel open, the refusal where it was

    refuse = false;
    ask();
    await screen.findByRole("button", { name: words["validation.resume_asked"] });
    expect(posted()).toEqual(["applai-panel", "applai-panel", "applai-wake"]);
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

  it.each(["fr", "en"] as const)("shows send_error alert and authorizes applAI to send again in %s", async (language) => {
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

  describe("a send authorized while the screen stays open", () => {
    const authorized = aFormReview({ state: "validated", send_authorized: true });
    /** The screen on an authorized send, then what each later read answers; the last one stays. */
    const opened = async (...reads: (FormReview | Response)[]) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let read = -1;
      const { calls } = await openValidation({
        "GET /api/applications/1/review": () => (++read === 0 ? authorized : reads[Math.min(read, reads.length) - 1]),
      }, "fr", authorized);
      const reviews = () => calls.filter((c) => c.method === "GET" && c.path === "/api/applications/1/review").length;
      return { calls, reviews };
    };
    afterEach(() => vi.useRealTimers());

    it("shows why it failed and offers it again, a read that fails in between changing nothing", async () => {
      const { calls } = await opened(new Response(null, { status: 500 }), aFormReview({ state: "validated", send_error: "send_no_tab" }));
      await act(() => vi.advanceTimersByTimeAsync(3000));
      expect(screen.getByRole("button", { name: fr["validation.send_authorized"] })).toBeTruthy();

      await act(() => vi.advanceTimersByTimeAsync(3000));
      expect(screen.getByRole("alert").textContent).toContain(fr["message.send_no_tab"]);
      expect((screen.getByRole("button", { name: fr["validation.all_good"] }) as HTMLButtonElement).disabled).toBe(false);
      expect(calls.filter((c) => c.method === "POST")).toEqual([]);
    });

    it("shows it sent, and reads no more", async () => {
      const { reviews } = await opened(aFormReview({ state: "sent", send_authorized: true }));
      await act(() => vi.advanceTimersByTimeAsync(3000));
      expect(screen.getByText(fr["applications.state.sent"])).toBeTruthy();
      expect(screen.queryByRole("button", { name: fr["validation.send_authorized"] })).toBeNull();

      const read = reviews();
      await act(() => vi.advanceTimersByTimeAsync(9000));
      expect(reviews()).toBe(read);
    });
  });

  describe("reopening the answers", () => {
    const REOPEN = "POST /api/applications/1/reopen-answers";
    const reopens = (calls: { method: string; path: string }[]) =>
      calls.filter((c) => c.method === "POST" && c.path === "/api/applications/1/reopen-answers");

    it.each(["reviewed", "form_checked"] as const)("asks to confirm, then opens the Correct screen of a %s application", async (state) => {
      const { calls, words } = await openValidation({
        [REOPEN]: new Response(null, { status: 204 }),
        "GET /api/applications/1/draft": aDraft(),
      }, "fr", aFormReview({ state }));

      fireEvent.click(screen.getByRole("button", { name: words["validation.reopen"] }));
      expect(screen.getByText(words["validation.reopen_question"])).toBeTruthy();
      expect(reopens(calls)).toHaveLength(0);

      fireEvent.click(screen.getByRole("button", { name: words["validation.reopen_confirm"] }));
      await waitFor(() => expect(calls.some((c) => c.path === "/api/applications/1/draft")).toBe(true));
      expect(reopens(calls)).toHaveLength(1);
      expect(screen.queryByRole("button", { name: words["validation.reopen"] })).toBeNull();
    });

    it("calls nothing when the confirmation is cancelled, and the screen stays", async () => {
      const { calls, words } = await openValidation({ [REOPEN]: new Response(null, { status: 204 }) }, "en", aFormReview({ state: "reviewed" }));

      fireEvent.click(screen.getByRole("button", { name: words["validation.reopen"] }));
      fireEvent.click(screen.getByRole("button", { name: words["correct.cancel"] }));

      expect(reopens(calls)).toHaveLength(0);
      expect(screen.queryByText(words["validation.reopen_question"])).toBeNull();
      expect(screen.getByRole("button", { name: words["validation.reopen"] })).toBeTruthy();
      expect(calls.some((c) => c.path === "/api/applications/1/draft")).toBe(false);
    });

    it("is not offered on a validated application", async () => {
      const { words } = await openValidation({}, "fr", aFormReview({ state: "validated" }));

      expect(screen.queryByRole("button", { name: words["validation.reopen"] })).toBeNull();
    });

    it("shows the refusal, keeps the screen, and a second click asks again", async () => {
      let refuse = true;
      const { calls, words } = await openValidation({
        [REOPEN]: () => (refuse ? new Response("conflict", { status: 409 }) : new Response(null, { status: 204 })),
        "GET /api/applications/1/draft": aDraft(),
      }, "fr", aFormReview({ state: "reviewed" }));
      const confirm = () => fireEvent.click(screen.getByRole("button", { name: words["validation.reopen_confirm"] }));

      fireEvent.click(screen.getByRole("button", { name: words["validation.reopen"] }));
      confirm();
      await screen.findByText(words["validation.action_failed"]);
      expect(screen.getByRole("heading", { name: "Chef de quai" })).toBeTruthy();
      expect(calls.some((c) => c.path === "/api/applications/1/draft")).toBe(false);

      // The confirmation stays open: the same click asks again.
      refuse = false;
      confirm();
      await waitFor(() => expect(calls.some((c) => c.path === "/api/applications/1/draft")).toBe(true));
      expect(reopens(calls)).toHaveLength(2);
    });

    it("words the refusal the API gives a message code for", async () => {
      const { words } = await openValidation({
        [REOPEN]: () => Response.json({ detail: "validation_stale" }, { status: 409 }),
      }, "en", aFormReview({ state: "form_checked" }));

      fireEvent.click(screen.getByRole("button", { name: words["validation.reopen"] }));
      fireEvent.click(screen.getByRole("button", { name: words["validation.reopen_confirm"] }));

      await screen.findByText(words["message.validation_stale"]);
    });
  });
});
