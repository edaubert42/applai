import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aCard, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => vi.unstubAllGlobals());

const fill = (template: string, values: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name]));

const board = () =>
  applicationsRoutes({
    in_progress: [aRow({ id: 3, offer_id: 3, title: "Assistant douane", state: "filled", contract_type: "internship" })],
    waiting: [
      aRow({ contract_type: "permanent" }),
      aRow({ id: 2, offer_id: 2, title: "Analyste logistique", state: "form_checked", contract_type: "fixed_term" }),
      aRow({ id: 5, offer_id: 5, title: "Gestionnaire de flotte", contract_type: null }),
    ],
    sent: [aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent", contract_type: "permanent" })],
  });
const offers = reviewRoutes({
  to_review: [
    aCard({ id: 1, title: "Ingénieur logiciel", contract_type: "permanent" }),
    aCard({ id: 2, title: "Développeuse web", contract_type: "fixed_term" }),
  ],
});

async function openScreen(language: "fr" | "en" = "fr") {
  fakeApi({ ...offers, ...board() });
  if (language === "en") localStorage.setItem("applai.language", "en");
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: (language === "en" ? en : fr)["nav.applications"] }));
  await screen.findAllByRole("region");
}

const menuName = (label: string) => new RegExp(`^${label} \\(`);
const filter = (words: typeof fr = fr) => screen.getByRole("button", { name: menuName(words["review.contract.label"]) });
const pick = (name: string) => {
  fireEvent.click(filter());
  fireEvent.click(screen.getByRole("menuitemradio", { name }));
};
const titles = () => screen.queryAllByRole("heading", { level: 3 }).map((heading) => heading.textContent);

describe("the contract filter of the Applications dashboard", () => {
  it.each([
    ["fr", fr, "Stage"],
    ["en", en, "Internship"],
  ] as const)("shows each row's contract type, and none for an offer without one, in %s", async (language, words, internship) => {
    await openScreen(language);

    const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);
    expect(rowOf("Assistant douane").getByText(internship)).toBeTruthy();
    expect(rowOf("Chef de quai").getByText(words["contract.permanent"])).toBeTruthy();
    expect(rowOf("Analyste logistique").getByText(words["contract.fixed_term"])).toBeTruthy();
    for (const type of ["permanent", "fixed_term", "internship", "apprenticeship"] as const) {
      expect(rowOf("Gestionnaire de flotte").queryByText(words[`contract.${type}`])).toBeNull();
    }
  });

  it.each([
    ["fr", fr, ["Tous (5)", "CDI (2)", "CDD (1)", "Stage (1)", "Alternance (0)"]],
    ["en", en, ["All (5)", "Permanent (2)", "Fixed-term (1)", "Internship (1)", "Apprenticeship (0)"]],
  ] as const)("has the menu of the Review screen, with each type's count over every group, in %s", async (language, words, names) => {
    await openScreen(language);

    fireEvent.click(filter(words));
    const items = screen.getAllByRole("menuitemradio");
    expect(items.map((item) => item.textContent)).toEqual(names);
    expect(items[0]!.getAttribute("aria-checked")).toBe("true");
  });

  it("shows only the applications of the chosen type in every group, and every one again with Tous", async () => {
    await openScreen();

    pick("CDI (2)");
    expect(titles()).toEqual(["Chef de quai", "Agent de transit"]);
    expect(filter().textContent).toBe("CDI (2)");
    expect(screen.getByRole("region", { name: fill(fr["applications.group.in_progress"], { n: 1 }) })).toBeTruthy();

    pick("Alternance (0)");
    expect(titles()).toEqual([]);

    pick("Tous (5)");
    expect(titles()).toHaveLength(5);
  });

  it("is shared with the Review screen, in both directions, and kept across reloads", async () => {
    await openScreen();
    pick("CDD (1)");
    fireEvent.click(screen.getByRole("button", { name: fr["nav.review"] }));
    await screen.findByRole("button", { name: /Développeuse web/ });
    expect(filter().textContent).toBe("CDD (1)");
    expect(screen.queryByRole("button", { name: /Ingénieur logiciel/ })).toBeNull();

    pick("CDI (1)");
    cleanup();
    fakeApi({ ...offers, ...board() });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: fr["nav.applications"] }));
    await screen.findAllByRole("region");
    expect(filter().textContent).toBe("CDI (2)");
    expect(titles()).toEqual(["Chef de quai", "Agent de transit"]);
  });
});
