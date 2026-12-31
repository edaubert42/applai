import { useCallback, useState } from "react";
import type { Applications } from "./api";
import ApplicationsScreen from "./applications/ApplicationsScreen";
import { DemoProvider, useDemo } from "./shared/lib/demo";
import GenerateScreen from "./generate/GenerateScreen";
import InsightsScreen from "./insights/InsightsScreen";
import Mark from "./shared/Mark";
import NoticeBell from "./header/NoticeBell";
import ReviewScreen from "./review/ReviewScreen";
import SettingsScreen from "./settings/SettingsScreen";
import { SettingsProvider, useSettings } from "./shared/lib/settings";

const pages = ["review", "applications", "generate", "insights", "settings"] as const;
type Page = (typeof pages)[number];

const pill = "min-h-11 cursor-pointer rounded-pill px-5 font-medium focus-visible:outline-2 focus-visible:outline-link";

export default function App() {
  return (
    <SettingsProvider>
      <DemoProvider>
        <Shell />
      </DemoProvider>
    </SettingsProvider>
  );
}

function Shell() {
  const { t } = useSettings();
  const demo = useDemo();
  const [chosen, setChosen] = useState<Page | null>(null);
  const page = chosen ?? "review";
  const [scanEnds, setScanEnds] = useState(0); // each scan that ends asks for the notices again
  const [board, setBoard] = useState<Applications | null>(null); // kept from tab to tab: shown at once, then read again
  const scanEnded = useCallback(() => setScanEnds((count) => count + 1), []);
  // The application a reply's card asks for, until Applications shows it: a new object at each click.
  const [sought, setSought] = useState<{ id: number } | null>(null);
  const foundSought = useCallback(() => setSought(null), []);
  const openApplication = useCallback((id: number) => {
    setSought({ id });
    setChosen("applications");
  }, []);
  // « /?offer=12 » asks for one offer's card: kept until it is shown, then dropped from the address.
  const [asked, setAsked] = useState(() => new URLSearchParams(window.location.search).get("offer"));
  const askedShown = useCallback(() => {
    setAsked(null);
    const url = new URL(window.location.href);
    url.searchParams.delete("offer");
    window.history.replaceState(window.history.state, "", url);
  }, []);

  return (
    <div className="min-h-screen bg-background font-sans text-text">
      {demo && (
        <p role="note" className="border-b border-unknown-border bg-unknown-bg px-6 py-2 text-center text-sm font-medium text-unknown">
          {t("demo.banner")}
        </p>
      )}
      <header className="flex flex-wrap items-center gap-4 border-b border-border bg-surface px-6 py-3">
        <div className="flex items-center gap-2">
          <Mark />
          <span className="text-lg font-semibold">{t("app.name")}</span>
        </div>
        <nav aria-label={t("nav.label")} className="mx-auto flex gap-1 rounded-pill bg-raised p-1">
          {pages.map((name) => (
            <button
              key={name}
              type="button"
              aria-current={name === page ? "page" : undefined}
              onClick={() => {
                setChosen(name);
                setSought(null);
              }}
              className={`${pill} ${name === page ? "blue-pill hover:brightness-90" : "text-muted hover:text-text"}`}
            >
              {t(`nav.${name}`)}
            </button>
          ))}
        </nav>
        {!demo && <NoticeBell scanEnds={scanEnds} onOpenSettings={() => setChosen("settings")} onOpenApplication={openApplication} />}
      </header>
      <main className="mx-auto min-w-0 max-w-5xl overflow-x-clip p-6 has-[[data-wide]]:max-w-350">
        <h1 className="mb-4 text-2xl font-semibold">{t(`nav.${page}`)}</h1>
        {page === "review" ? (
          <ReviewScreen onScanEnded={scanEnded} asked={asked} onAskedShown={askedShown} />
        ) : page === "applications" ? (
          <ApplicationsScreen groups={board} onLoaded={setBoard} sought={sought} onFound={foundSought} />
        ) : page === "generate" ? (
          <GenerateScreen groups={board} onLoaded={setBoard} />
        ) : page === "settings" ? (
          <SettingsScreen />
        ) : (
          <InsightsScreen />
        )}
      </main>
    </div>
  );
}
