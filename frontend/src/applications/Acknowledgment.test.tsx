import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import fr from "../locales/fr.json";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const AT = "2026-12-12T08:00:00Z";
const day = new Date(AT).toLocaleDateString("fr", { day: "numeric", month: "short" });
const said = fr["applications.acknowledged"].replace("{day}", day);
const card = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);

describe("an acknowledgment read in a mail", () => {
  it("shows its date in the panel of a sent or refused one, and nothing in one without", async () => {
    fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({
        sent: [
          aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent", acknowledged_at: AT }),
          aRow({ id: 5, offer_id: 5, title: "Déclarant en douane", state: "sent" }),
        ],
        refused: [aRow({ id: 6, offer_id: 6, title: "Affréteur", state: "refused", acknowledged_at: AT })],
      }),
    });
    localStorage.setItem("applai.toggle", "sent");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await screen.findAllByRole("region");

    const panel = async (title: string) => {
      fireEvent.click(card(title).getByRole("button", { name: title }));
      return within(await screen.findByRole("complementary"));
    };
    expect((await panel("Agent de transit")).getByText(said)).toBeTruthy();
    expect((await panel("Déclarant en douane")).queryByText(/Réception confirmée/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: `${fr["applications.toggle.ended"]} 1` }));
    expect((await panel("Affréteur")).getByText(said)).toBeTruthy();
  });
});
