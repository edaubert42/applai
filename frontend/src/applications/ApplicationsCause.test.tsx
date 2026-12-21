import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aDraft, aRow, anAnswer, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);

async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
  const calls = fakeApi({ ...reviewRoutes(), ...routes });
  if (language === "en") localStorage.setItem("applai.language", "en");
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: (language === "en" ? en : fr)["nav.applications"] }));
  await screen.findAllByRole("region");
  return calls;
}

describe("the line of an application waiting on answers to correct", () => {
  it.each([
    ["fr", fr, "questions_missing", 2, "2 questions à compléter"],
    ["fr", fr, "questions_missing", 1, "1 question à compléter"],
    ["fr", fr, "sentences_flagged", 3, "3 phrases à vérifier"],
    ["fr", fr, "sentences_flagged", 1, "1 phrase à vérifier"],
    ["en", en, "questions_missing", 2, "2 questions to complete"],
    ["en", en, "sentences_flagged", 1, "1 sentence to check"],
  ] as const)("says what to correct, with its count, and one Correct button, in %s: %s %i", async (language, words, code, count, line) => {
    const row = aRow({ state: "drafted", cause: { code, count } });
    await openBoard(applicationsRoutes({ waiting: [row] }), language);

    expect(rowOf("Chef de quai").getByRole("alert").textContent).toBe(line);
    expect(rowOf("Chef de quai").getAllByRole("button", { name: words["correct.open"] })).toHaveLength(1);
    expect(rowOf("Chef de quai").queryByText(words["applications.next.drafted"])).toBeNull();
  });

  it("opens the Correct screen with its button, and the line goes once the answers are corrected", async () => {
    let board = applicationsRoutes({ waiting: [aRow({ state: "drafted", cause: { code: "questions_missing", count: 2 } })] })["GET /api/applications"];
    await openBoard({
      ...applicationsRoutes(),
      "GET /api/applications": () => board,
      "GET /api/applications/1/draft": aDraft([anAnswer()]),
    });
    expect(screen.getByText("2 questions à compléter")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: fr["correct.open"] }));
    await screen.findByRole("button", { name: fr["correct.back"] });
    board = applicationsRoutes({ waiting: [aRow({ state: "drafted", cause: null })] })["GET /api/applications"]; // corrected
    fireEvent.click(screen.getByRole("button", { name: fr["correct.back"] }));

    await screen.findAllByRole("region");
    await waitFor(() => expect(screen.queryByText(/à compléter/)).toBeNull());
    expect(screen.getByText(fr["applications.next.drafted"])).toBeTruthy();
  });
});

describe("one line per row", () => {
  it("shows only the server's cause on a row with every error at once, and none of their words", async () => {
    // Seen on 4 December: « site pas dans la liste », « lecture échouée » and « relevé en cours » together.
    const noisy = aRow({
      title: "Cariste",
      state: "created",
      form_url: "https://careers.brightlake.example/apply",
      form_url_error: "form_not_allowed",
      form_agent_error: "form_agent_failed",
      draft_error: "agent drafting failed: boom",
      fill_error: "fill_not_loaded",
      review_error: "review_failed",
      send_error: "send_not_confirmed",
      offer_closed: true,
      running: "form_reader",
      cause: { code: "no_form", count: null },
    });
    await openBoard(applicationsRoutes({ in_progress: [noisy] }));

    const row = rowOf("Cariste");
    expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([fr["applications.cause.no_form"]]);
    expect(row.queryByRole("status")).toBeNull();
    for (const text of [/agent drafting failed/, /fill_not_loaded|form_not_allowed|form_agent_failed/, /boom/, /failed|error/i]) {
      expect(row.queryByText(text)).toBeNull();
    }
  });

  it("shows no English text and no error code on any row, in French", async () => {
    const rows = [
      aRow({ id: 1, offer_id: 1, title: "Poste un", state: "created", form_url_error: "page_http:403", cause: { code: "no_form", count: null } }),
      aRow({ id: 2, offer_id: 2, title: "Poste deux", state: "form_captured", draft_error: "agent drafting failed: timeout", cause: { code: "step_failed", count: null } }),
      aRow({ id: 3, offer_id: 3, title: "Poste trois", state: "answers_checked", fill_error: "fill_sign_in_needed", cause: { code: "sign_in", count: null } }),
      aRow({ id: 4, offer_id: 4, title: "Poste quatre", state: "filled", review_error: "review_failed", cause: { code: "step_failed", count: null } }),
    ];
    await openBoard(applicationsRoutes({ in_progress: rows }));

    for (const title of ["Poste un", "Poste deux", "Poste trois", "Poste quatre"]) {
      const [alert] = rowOf(title).getAllByRole("alert");
      expect(rowOf(title).getAllByRole("alert")).toHaveLength(1);
      expect(alert?.textContent).not.toMatch(/[a-z]+_[a-z_]+|timeout|failed|http|error/i);
    }
  });

  it("shows the Claude in Chrome line over the server's cause, then the server's once it is connected", async () => {
    const row = aRow({ state: "answers_checked", cause: { code: "step_failed", count: null }, fill_error: "fill_not_loaded" });
    let connected = false;
    await openBoard({
      ...applicationsRoutes({ in_progress: [row] }),
      "GET /api/browser/status": () => ({ connected, last_asked_at: null }),
    });
    await waitFor(() => expect(rowOf("Chef de quai").getByText(fr["applications.cause.chrome"])).toBeTruthy());
    expect(rowOf("Chef de quai").queryByText(fr["applications.cause.step_failed"])).toBeNull();

    connected = true;
    cleanup();
    await openBoard({
      ...applicationsRoutes({ in_progress: [row] }),
      "GET /api/browser/status": () => ({ connected, last_asked_at: null }),
    });
    await waitFor(() => expect(rowOf("Chef de quai").getByText(fr["applications.cause.step_failed"])).toBeTruthy());
    expect(rowOf("Chef de quai").queryByText(fr["applications.cause.chrome"])).toBeNull();
  });

  it("says the reader could not use its tab, not the hook's words, and Retry reads it again once", async () => {
    const reason = "Your tab 812 is not in the group yet: wait, then call tabs_context_mcp.";
    const error = { form_agent_error: "form_agent_tab", form_agent_reason: reason };
    const row = aRow({ id: 4, offer_id: 4, state: "created", ...error, cause: { code: "tab_unusable", count: null } });
    const calls = await openBoard(applicationsRoutes({ in_progress: [row] }));

    expect(rowOf("Chef de quai").getByRole("alert").textContent).toBe(fr["applications.cause.tab_unusable"]);
    expect(rowOf("Chef de quai").queryByText(reason)).toBeNull(); // the owner's, in the row's data
    fireEvent.click(rowOf("Chef de quai").getByRole("button", { name: fr["applications.retry"] }));
    await waitFor(() =>
      expect(calls.filter((call) => call.method === "POST")).toEqual([
        { method: "POST", path: "/api/applications/4/retry-capture", body: undefined },
      ]),
    );
  });
});
