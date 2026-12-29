import { fireEvent, render, screen, within } from "@testing-library/react";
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

const groups = {
  in_progress: [aRow({ id: 3, offer_id: 3, title: "Assistant douane", state: "filled" })],
  waiting: [
    aRow(),
    aRow({ id: 2, offer_id: 2, title: "Analyste logistique", state: "form_checked" }),
  ],
  sent: [aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent" })],
  dropped: [],
  archived: [],
};

async function openScreen(
  routes: Parameters<typeof fakeApi>[0] = applicationsRoutes(groups),
  language: "fr" | "en" = "fr",
) {
  const calls = fakeApi({ ...reviewRoutes(), ...routes });
  if (language === "en") localStorage.setItem("applai.language", "en"); // as chosen on Réglages
  render(<App />);
  const nav = language === "en" ? en["nav.applications"] : fr["nav.applications"];
  fireEvent.click(screen.getByRole("button", { name: nav }));
  await screen.findAllByRole("region");
  return calls;
}

describe("the steps line of a card", () => {
  it("joins the dots by a line filled up to the current step", async () => {
    await openScreen();
    const lines = (title: string) =>
      Array.from((screen.getAllByText(title)[0]!.closest("li") as HTMLElement).querySelectorAll<HTMLElement>('[data-line="done"], [data-line="next"]'))
        .map((line) => line.dataset.line);

    expect(lines("Chef de quai")).toEqual(["done", "next", "next", "next"]); // drafted: step 2
    expect(lines("Analyste logistique")).toEqual(["done", "done", "done", "next"]); // form_checked: step 4
  });

  it("shows no line on a sent application, a dropped one or an old-workflow one", async () => {
    const old = aRow({ id: null, offer_id: 9, title: "Gestionnaire de flotte", state: "sent", origin: "old_workflow" });
    const dropped = aRow({ id: 5, offer_id: 5, title: "Offre abandonnée", state: "dropped", reasons: ["salary"] });
    await openScreen(applicationsRoutes({ in_progress: [old], sent: groups.sent, dropped: [dropped] }));

    const marks = (title: string) =>
      within(screen.getByText(title).closest("li") as HTMLElement).queryAllByText(/./, { selector: "[data-step]" });
    expect(marks("Gestionnaire de flotte")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: `${fr["applications.toggle.sent"]} 1` }));
    expect(marks("Agent de transit")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: `${fr["applications.toggle.ended"]} 1` }));
    expect(marks("Offre abandonnée")).toHaveLength(0);
  });
});
