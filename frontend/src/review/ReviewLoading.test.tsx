import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { REVIEW, aCard, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => vi.unstubAllGlobals());

/** The screen opened on an answer the test gives when it chooses. */
function openHeld() {
  let answer: (value: unknown) => void = () => {};
  let cards: unknown = new Promise((resolve) => (answer = resolve));
  fakeApi({
    ...reviewRoutes(),
    [REVIEW("to_review")]: () => cards,
    "POST /api/offers/1/reread": {},
    "POST /api/offers": { added: true },
  });
  render(<App />);
  const hold = () => (cards = new Promise((resolve) => (answer = resolve)));
  return { hold, answer: (value: unknown) => act(async () => answer(value)) };
}

describe("the loading line of the offers", () => {
  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("is read by a screen reader while the first answer is awaited, in %s", (language, words) => {
    localStorage.setItem("applai.language", language);
    openHeld();

    expect(screen.getByRole("status").textContent).toBe(words["screen.loading"]);
  });

  it.each([
    ["the list", [aCard()], fr["card.about"]],
    ["the error", new Response("boom", { status: 500 }), fr["review.error"]],
  ])("is gone once %s is shown", async (_, reply, shown) => {
    const { answer } = openHeld();

    await answer(reply);

    expect(await screen.findByText(shown)).toBeTruthy();
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
  });

  it("never comes back on a refresh of a list already shown, and does on a screen opened again", async () => {
    const { hold, answer } = openHeld();
    await answer([aCard({ can_reread: true, full_text_read: false })]);

    hold();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: fr["card.reread"] })));
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
    await answer(new Response("boom", { status: 500 }));

    expect(screen.getByRole("alert").textContent).toBe(fr["review.error"]);
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();

    hold();
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["nav.review"] }));
    expect(screen.getByText(fr["screen.loading"])).toBeTruthy(); // nothing is shown there yet
  });

  it("does not take the error's place when the cards load again after a first failure", async () => {
    const { hold, answer } = openHeld();
    await answer(new Response("boom", { status: 500 }));

    hold();
    fireEvent.click(await screen.findByRole("button", { name: fr["review.add.open"] }));
    fireEvent.change(screen.getByRole("textbox", { name: fr["review.add.label"] }), {
      target: { value: "https://jobs.example.org/acme/ingenieur-logiciel" },
    });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: fr["review.add.submit"] })));

    expect(screen.getByRole("alert").textContent).toBe(fr["review.error"]);
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
  });
});
