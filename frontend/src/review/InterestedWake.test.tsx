import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../App";
import { DECISION, aCard, fakeApi, reviewRoutes } from "../fake-api";
import fr from "../locales/fr.json";

// « Intéressé » asks the extension for a tab (#1045): the screen wakes it (extension/wake.js), as
// final validation does after its ask, so the tab opens now, not at its next alarm.
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

async function decide(key: "card.interested" | "card.later", answer: unknown = {}) {
  const calls = fakeApi({ ...reviewRoutes({ to_review: [aCard()] }), [DECISION(1)]: answer });
  const wake = vi.spyOn(window, "postMessage");
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: /Ingénieur logiciel/ }));
  fireEvent.click(within(screen.getByRole("article", { name: /Ingénieur logiciel/ })).getByRole("button", { name: fr[key] }));
  await waitFor(() => expect(calls.filter((call) => call.path === "/api/offers/1/decision")).toHaveLength(1));
  return wake;
}

it("wakes the extension once « Intéressé » is taken, with a message that carries nothing", async () => {
  const wake = await decide("card.interested");
  await waitFor(() => expect(wake.mock.calls).toEqual([[{ type: "applai-wake" }, window.location.origin]]));
});

it("wakes nothing for « Plus tard », nor for an « Intéressé » the API refuses", async () => {
  const later = await decide("card.later");
  await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
  expect(later).not.toHaveBeenCalled();
  cleanup();

  const refused = await decide("card.interested", new Response("no", { status: 500 }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(refused).not.toHaveBeenCalled();
});
