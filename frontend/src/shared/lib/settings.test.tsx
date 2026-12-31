import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SettingsProvider, useSettings } from "./settings";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const DAYS = Array.from({ length: 20 }, (_, i) => `2026-11-${String(i + 1).padStart(2, "0")}`);

function Dates() {
  const { formatTime, formatDate, formatDay, setLanguage, setTheme } = useSettings();
  return (
    <>
      <button onClick={() => setTheme("light")} aria-label="theme" />
      <button onClick={() => setLanguage("en")} aria-label="English" />
      <ul>{DAYS.map((day) => <li key={day}>{[formatDate(day), formatDay(`${day}T12:00:00Z`), formatTime(`${day}T12:00:00Z`)].join(" | ")}</li>)}</ul>
    </>
  );
}

it("makes its three date formats once per language, whatever the rows and the renders", () => {
  const made = vi.spyOn(Intl, "DateTimeFormat");
  render(<SettingsProvider><Dates /></SettingsProvider>);
  fireEvent.click(screen.getByLabelText("theme"));

  expect(made).toHaveBeenCalledTimes(3);
  expect(screen.getAllByRole("listitem")[0]?.textContent).toMatch(/^1 novembre 2026 \| 1 nov\. \| 1 nov\., \d\d:00$/);

  fireEvent.click(screen.getByLabelText("English"));

  expect(made).toHaveBeenCalledTimes(6);
  expect(screen.getAllByRole("listitem")[0]?.textContent).toMatch(/^November 1, 2026 \| Nov 1 \| Nov 1, /);
});
