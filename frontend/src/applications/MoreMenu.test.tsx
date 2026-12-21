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

const fill = (template: string, values: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name]));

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

const groupNamed =(name: string) => within(screen.getByRole("region", { name }));

describe("the « ⋯ » menu", () => {
  it("closes the « ⋯ » menu on a click outside it and once an action in it is chosen", async () => {
    await openScreen();
    const row = within(groupNamed(fill(fr["applications.group.in_progress"], { n: 3 })).getAllByRole("listitem")[0] as HTMLElement);
    const summary = row.getByLabelText(fr["applications.more"]);
    const menu = summary.closest("details") as HTMLDetailsElement;

    fireEvent.click(summary);
    expect(menu.open).toBe(true);
    fireEvent.click(menu); // a click inside keeps it open
    expect(menu.open).toBe(true);
    fireEvent.click(document.body);
    expect(menu.open).toBe(false);

    fireEvent.click(summary);
    fireEvent.click(row.getByRole("button", { name: fr["validation.drop"] }));
    expect(menu.open).toBe(false);
  });

  it("opens the « ⋯ » menu upward near the bottom of the viewport and downward otherwise", async () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(800);
    await openScreen(
      applicationsRoutes({
        waiting: [
          aRow({ id: 1, offer_id: 1, title: "Premier poste" }),
          aRow({ id: 2, offer_id: 2, title: "Dernier poste" }),
        ],
      }),
    );

    const rows = groupNamed(fill(fr["applications.group.in_progress"], { n: 2 })).getAllByRole("listitem");
    const topMenu = within(rows[0] as HTMLElement).getByLabelText(fr["applications.more"]).closest("details") as HTMLDetailsElement;
    const bottomMenu = within(rows[1] as HTMLElement).getByLabelText(fr["applications.more"]).closest("details") as HTMLDetailsElement;

    topMenu.getBoundingClientRect = () => ({ top: 100, bottom: 144, left: 0, right: 0, width: 44, height: 44, x: 0, y: 100, toJSON: () => ({}) });
    bottomMenu.getBoundingClientRect = () => ({ top: 720, bottom: 764, left: 0, right: 0, width: 44, height: 44, x: 0, y: 720, toJSON: () => ({}) });

    fireEvent.click(within(topMenu).getByText((_, el) => el?.tagName === "SUMMARY"));
    const topPanel = within(topMenu).getByRole("link", { name: fr["applications.offer"] }).parentElement as HTMLElement;
    expect(topPanel.className).toContain("mt-2");
    expect(topPanel.className).not.toContain("bottom-full");

    fireEvent.click(within(bottomMenu).getByText((_, el) => el?.tagName === "SUMMARY"));
    const bottomPanel = within(bottomMenu).getByRole("link", { name: fr["applications.offer"] }).parentElement as HTMLElement;
    expect(bottomPanel.className).toContain("bottom-full");
    expect(bottomPanel.className).toContain("mb-2");
    expect(bottomPanel.className).not.toContain("mt-2");
  });
});
