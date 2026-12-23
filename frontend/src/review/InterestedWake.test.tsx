import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../App";
import { DECISION, aCard, fakeApi, reviewRoutes } from "../fake-api";
import fr from "../locales/fr.json";

// « Intéressé » asks the extension for a tab (#1045): the screen opens its side panel, in the click,
// then wakes it (extension/wake.js), as final validation does after its ask.
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const PANEL = [{ type: "applai-panel" }, window.location.origin], WAKE = [{ type: "applai-wake" }, window.location.origin];

type Key = "card.interested" | "card.later" | "card.notInterested";

/** Clicks key on the card; order: what the page posted to its window and asked the API, as it went. */
async function decide(key: Key, answer: unknown = {}, press?: string) {
  const order: string[] = [];
  fakeApi({ ...reviewRoutes({ to_review: [aCard()] }), [DECISION(1)]: () => (order.push("request"), answer) });
  const post = vi.spyOn(window, "postMessage").mockImplementation((message: { type: string }) => void order.push(message.type));
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: /Ingénieur logiciel/ }));
  if (press) fireEvent.keyDown(document.body, { key: press });
  else fireEvent.click(within(screen.getByRole("article", { name: /Ingénieur logiciel/ })).getByRole("button", { name: fr[key] }));
  return { post, order };
}

it.each([["its button", undefined], ["the right arrow", "ArrowRight"]])(
  "opens the panel before « Intéressé » is posted, by %s, then wakes the extension", async (_, press) => {
    const { post, order } = await decide("card.interested", {}, press);

    await waitFor(() => expect(post.mock.calls).toEqual([PANEL, WAKE]));
    expect(order).toEqual(["applai-panel", "request", "applai-wake"]);
  });

it("keeps the panel open and shows its message for an « Intéressé » the API refuses, and wakes nothing", async () => {
  const { post } = await decide("card.interested", new Response("no", { status: 500 }));

  expect((await screen.findByRole("alert")).textContent).toBe(fr["decision.error"]);
  expect(post.mock.calls).toEqual([PANEL]);
});

it("opens and wakes nothing for « Plus tard »", async () => {
  const { post } = await decide("card.later");

  await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
  expect(post).not.toHaveBeenCalled();
});

it("opens nothing for « Pas intéressé »", async () => {
  const { post, order } = await decide("card.notInterested");

  fireEvent.click(screen.getByRole("button", { name: new RegExp(fr["reason.salary"]) }));
  fireEvent.click(screen.getByRole("button", { name: fr["decline.save"] }));

  await waitFor(() => expect(order).toEqual(["request"]));
  expect(post).not.toHaveBeenCalled();
});
