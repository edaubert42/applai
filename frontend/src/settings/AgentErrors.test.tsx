import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Service } from "../api";
import { aService, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => vi.unstubAllGlobals());

const STOPS = [
  "rate_limit",
  "exit",
  "timeout",
  "api_error",
  "interrupted",
  "unreadable_output",
  "chrome_not_connected",
  "not_locked",
  "no_screenshot",
  "sign_in",
  "no_form",
] as const;

// An id the translation files do not name shows as written.
const failed = (errors: readonly string[]): Service[] =>
  errors.map((last_error, i) => aService({ id: `agent-${i}`, state: "red", last_error, hint: "claude_login" }));

/** The cards of the bell's panel, then Settings' agent rows, of these agents in `language`. */
async function openBoth(language: "fr" | "en", agents: Service[]) {
  const words = language === "en" ? en : fr;
  fakeApi({ ...reviewRoutes(), ...servicesRoutes({ agents }) });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.settings"] }));
  fireEvent.click(screen.getByRole("button", { name: fr[`language.${language}`] }));
  const sidebar = within(screen.getByRole("navigation", { name: words["settings.sections"] }));
  fireEvent.click(sidebar.getByRole("button", { name: words["settings.section.agents"] }));
  const region = await screen.findByRole("region", { name: words["settings.category.agents"] });
  const rows = within(region).getAllByRole("listitem");
  fireEvent.click(within(screen.getByRole("banner")).getByRole("button", { name: new RegExp(`^${words["notices.title"]}`) }));
  const panel = screen.getByRole("dialog", { name: words["notices.title"] });
  return { words, rows, items: [...panel.querySelectorAll<HTMLElement>("li[aria-label]")] };
}

describe("an agent's last error", () => {
  it.each(["fr", "en"] as const)("reads as a sentence on its card and in Settings, in %s", async (language) => {
    const { words, rows, items } = await openBoth(language, failed(STOPS));

    for (const shown of [items, rows]) {
      expect(shown).toHaveLength(STOPS.length);
      STOPS.forEach((code, i) => {
        const item = within(shown[i] as HTMLElement);
        expect(item.getByText(words[`message.${code}`])).toBeTruthy();
        expect(item.queryByText(code)).toBeNull();
      });
    }
  });

  it.each(["fr", "en"] as const)("is shown as given when it is a refusal or an unknown code, in %s", async (language) => {
    const given = ["refused: the title is too long; a bullet names Brindille Logistique", "brand_new_code"];
    const { rows, items } = await openBoth(language, failed(given));

    for (const shown of [items, rows]) {
      given.forEach((text, i) => expect(within(shown[i] as HTMLElement).getByText(text)).toBeTruthy());
    }
  });

  it("is not shown in Réglages once the agent is green again", async () => {
    const recovered = aService({ id: "triage", state: "green", last_error: "timeout" });
    const { rows } = await openBoth("fr", [recovered]);

    expect(within(rows[0] as HTMLElement).queryByText(fr["message.timeout"])).toBeNull();
  });
});
