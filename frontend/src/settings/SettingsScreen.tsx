import { useEffect, useState, type ReactNode } from "react";
import { api, type Category, type Service, type ServiceState, type Services, type WritingRule } from "../api";
import ReloadExtension, { SignIn } from "../shared/ReloadExtension";
import { ServiceLogo } from "../shared/ServiceLogo";
import { useAskedAgain } from "../shared/lib/asked-again";
import { serverMessages } from "../shared/lib/server-message";
import { modelName, serviceHint, serviceName } from "../shared/lib/service-state";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

const SECTIONS = ["general", "writing", "sources", "agents", "applai"] as const;
type Section = (typeof SECTIONS)[number];

/** The categories of /api/services each services section lists; general and writing list none. */
const SECTION_CATEGORIES: Partial<Record<Section, Category[]>> = {
  sources: ["sites", "mailbox"],
  agents: ["agents"],
  applai: ["applai"],
};

const isExtension = (service: Service) => service.id === "extension";

/** The rows of a category; the extension's, which the API keeps in `sites`, come last in applAI instead. */
function rowsOf(services: Services, category: Category): { service: Service; category: Category }[] {
  const own = services[category].filter((service) => category !== "sites" || !isExtension(service));
  const extension = category === "applai" ? services.sites.filter(isExtension) : [];
  return [...own.map((service) => ({ service, category })), ...extension.map((service) => ({ service, category: "sites" as const }))];
}

/**
 * The Réglages page: a sidebar of five sections, of which only the one clicked is shown (it opens on Général, the choice
 * is the component's state). Général: the theme and the language, each in its own block, and the CV block.
 * Rédaction: the candidate's writing rules (listed newest first, editable and deletable, general ones added here).
 * Sources, Agents and applAI: every service in its own block, by category, its state as a light, as /api/services computes it.
 * The services are only shown: the sentence of one that is not green says what to do (an agent's also says its last
 * error), and nothing here signs in or sends;
 * the extension's row asking for a reload has a Relancer button (ReloadExtension), which reloads the extension only;
 * the LinkedIn row, stopped by a warning, has « Reprendre » (LinkedInStop); a source whose alerts stopped has
 * `I stopped this alert` (SilentAlert); a site Chrome is signed out of has `Sign in` (SignIn). The services are asked
 * again each minute, so what ended goes with no click.
 * (settings.tsx is the theme and language context, not this page.)
 */
export default function SettingsScreen() {
  const { t } = useSettings();
  const [section, setSection] = useState<Section>("general");
  const [services, setServices] = useState<Services | null>(null);
  const [failed, setFailed] = useState(false);

  const asks = useAskedAgain();

  useEffect(() => {
    let current = true;
    api.services().then(
      (loaded) => {
        if (!current) return;
        setServices(loaded);
        setFailed(false);
      },
      () => current && setFailed(true),
    );
    return () => {
      current = false;
    };
  }, [asks]);

  const categories = SECTION_CATEGORIES[section];

  return (
    <div className="mx-auto flex max-w-5xl gap-7">
      <nav aria-label={t("settings.sections")} className="flex w-40 shrink-0 flex-col gap-1 self-start">
        {SECTIONS.map((name) => (
          <button
            key={name}
            type="button"
            aria-current={name === section ? "true" : undefined}
            onClick={() => setSection(name)}
            className={`min-h-11 cursor-pointer rounded-block px-4 text-left font-medium focus-visible:outline-2 focus-visible:outline-link ${
              name === section ? "blue-pill hover:brightness-90" : "text-muted hover:text-text"
            }`}
          >
            {t(`settings.section.${name}`)}
          </button>
        ))}
      </nav>
      <div className="min-w-0 max-w-215 flex-1 space-y-7">
        {section === "general" && <Preferences />}
        {section === "writing" && <WritingRules />}
        {categories && failed && <p role="alert" className="text-minus">{t("settings.error")}</p>}
        {categories &&
          services &&
          categories.map((category) => (
            <section key={category} aria-labelledby={`category-${category}`} className="space-y-3">
              <h2 id={`category-${category}`} className="text-xl font-semibold">
                {t(`settings.category.${category}`)}
              </h2>
              <ul className="space-y-3">
                {rowsOf(services, category).map((row) => (
                  <ServiceRow key={row.service.id} service={row.service} category={row.category} onServices={setServices} />
                ))}
              </ul>
            </section>
          ))}
      </div>
    </div>
  );
}

/**
 * The candidate's writing rules, newest first: each rule can be edited (its text) or deleted.
 * A general rule, tied to no offer, shows as such; the field below the list adds one.
 */
function WritingRules() {
  const { t, formatTime } = useSettings();
  const [rules, setRules] = useState<WritingRule[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [draftText, setDraftText] = useState("");
  const [newText, setNewText] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionFailed, setActionFailed] = useState(false);

  useEffect(() => {
    let current = true;
    // A rule added before this answer arrives stays first, and once if the answer holds it too.
    const merge = (loaded: WritingRule[]) => (old: WritingRule[] | null) =>
      old === null ? loaded : [...old.filter((r) => !loaded.some((l) => l.id === r.id)), ...loaded];
    api.writingRules().then((loaded) => current && setRules(merge(loaded)), () => current && setLoadFailed(true));
    return () => { current = false; };
  }, []);

  function save(ruleId: number) {
    const trimmed = draftText.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setActionFailed(false);
    api.editWritingRule(ruleId, trimmed).then(
      (updated) => {
        setRules((old) => old && old.map((r) => (r.id === updated.id ? updated : r)));
        setEditingId(null);
        setBusy(false);
      },
      () => { setBusy(false); setActionFailed(true); },
    );
  }

  function add() {
    const trimmed = newText.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setActionFailed(false);
    api.addWritingRule(trimmed).then(
      (created) => {
        setRules((old) => [created, ...(old ?? [])]);
        setNewText("");
        setBusy(false);
      },
      () => { setBusy(false); setActionFailed(true); },
    );
  }

  function remove(ruleId: number) {
    if (busy) return;
    setBusy(true);
    setActionFailed(false);
    api.deleteWritingRule(ruleId).then(
      () => {
        setRules((old) => old && old.filter((r) => r.id !== ruleId));
        if (editingId === ruleId) setEditingId(null);
        setBusy(false);
      },
      () => { setBusy(false); setActionFailed(true); },
    );
  }

  const field = "min-h-11 w-full rounded-block border border-outline bg-raised px-4 py-2";
  // Not a named region: the regions of this page are the services' categories.
  return (
    <section className="space-y-3">
      <h2 className="text-xl font-semibold">{t("settings.rules")}</h2>
      {loadFailed && <p role="alert" className="text-minus">{t("settings.rules.error")}</p>}
      {actionFailed && <p role="alert" className="text-sm text-minus">{t("settings.rules.action_failed")}</p>}
      {rules !== null && rules.length === 0 && <p className="text-sm text-muted">{t("settings.rules.none")}</p>}
      {rules !== null && rules.length > 0 && (
        <ul className="space-y-3">
          {rules.map((rule) => {
            const origin = rule.application_id === null ? [t("settings.rules.general")] : [rule.title, rule.company];
            const meta = [...origin, formatTime(rule.created_at)].join(" · ");
            return (
              <li key={rule.id} className="space-y-2 rounded-block border border-border bg-surface px-5 py-4">
                {rule.passage && <p className="text-sm text-muted [overflow-wrap:anywhere]">{t("settings.rules.passage", { passage: rule.passage })}</p>}
                {editingId === rule.id ? (
                  <form onSubmit={(e) => { e.preventDefault(); save(rule.id); }} className="space-y-3">
                    <label className="block space-y-1">
                      <span className="text-sm text-muted">{t("settings.rules.text")}</span>
                      <textarea value={draftText} rows={2} onChange={(e) => setDraftText(e.target.value)} className={field} />
                    </label>
                    <div className="flex flex-wrap gap-3">
                      <button type="submit" disabled={busy || !draftText.trim()} className={button}>{t("settings.rules.save")}</button>
                      <button type="button" disabled={busy} onClick={() => { setEditingId(null); setActionFailed(false); }} className={button}>
                        {t("settings.rules.cancel")}
                      </button>
                    </div>
                  </form>
                ) : (
                  <>
                    <p className="[overflow-wrap:anywhere]">{rule.text}</p>
                    <p className="text-sm text-muted [overflow-wrap:anywhere]">{meta}</p>
                    <div className="flex flex-wrap gap-3">
                      <button type="button" disabled={busy} onClick={() => { setEditingId(rule.id); setDraftText(rule.text); setActionFailed(false); }} className={button}>
                        {t("settings.rules.edit")}
                      </button>
                      <button type="button" disabled={busy} onClick={() => remove(rule.id)} className={button}>{t("settings.rules.delete")}</button>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <form onSubmit={(e) => { e.preventDefault(); add(); }} className="space-y-3">
        <label className="block space-y-1">
          <span className="text-sm text-muted">{t("settings.rules.new")}</span>
          <textarea value={newText} rows={2} onChange={(e) => setNewText(e.target.value)} className={field} />
        </label>
        <button type="submit" disabled={busy || !newText.trim()} className={button}>{t("settings.rules.add")}</button>
      </form>
    </section>
  );
}

// A state's light and its halo.
const LIGHT: Record<ServiceState, string> = {
  red: "bg-status-red ring-status-red/22",
  orange: "bg-status-orange ring-status-orange/22",
  green: "bg-status-green ring-status-green/22",
};

function ServiceRow({ service, category, onServices }: { service: Service; category: Category; onServices: (services: Services) => void }) {
  const { t, lookup } = useSettings();
  const name = serviceName(service.id, lookup);
  const state = t(`settings.state.${service.state}`);
  const hint = serviceHint(service, lookup);
  const sub = [service.model && modelName(service.model), hint].filter(Boolean).join(" · ");
  const error = category === "agents" && service.state !== "green" ? service.last_error : null;

  return (
    <li className="flex min-h-21.5 items-center gap-4 rounded-block border border-border bg-surface px-5 py-4">
      <ServiceLogo id={service.id} category={category} name={name} size="lg" />
      <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
        <h3 className="text-[17px] font-semibold">{name}</h3>
        {sub && <p className="text-sm text-muted">{sub}</p>}
        {error && <p className="text-sm">{serverMessages(error, lookup)}</p>}
        <ReloadExtension service={service} onServices={onServices} />
        <SignIn service={service} />
        {service.stop_id !== undefined && <LinkedInStop stop={service.stop_id} since={service.last_error_at} onServices={onServices} />}
        {service.last_alert_at && <SilentAlert source={service.id} last={service.last_alert_at} onServices={onServices} />}
      </div>
      <span role="img" aria-label={state} title={state} className={`mr-1.5 size-4 shrink-0 rounded-full ring-5 ${LIGHT[service.state]}`} />
    </li>
  );
}

/** Since when LinkedIn's account is left alone, and « Reprendre », which ends that stop only and reads nothing. */
function LinkedInStop({ stop, since, onServices }: { stop: number; since: string | null; onServices: (services: Services) => void }) {
  const { t, formatTime } = useSettings();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  const end = () => {
    setBusy(true);
    setFailed(false);
    api
      .endLinkedInStop(stop)
      .then(api.services)
      .then(onServices, () => setFailed(true))
      .finally(() => setBusy(false));
  };

  return (
    <div className="mt-2 space-y-1">
      {since && <p className="text-sm text-muted">{t("services.resume.since", { time: formatTime(since) })}</p>}
      <button type="button" disabled={busy} onClick={end} className={button}>
        {t("services.resume")}
      </button>
      {failed && <p role="alert" className="text-minus">{t("services.resume.failed")}</p>}
    </div>
  );
}

/** When a silent source's last alert came, and `I stopped this alert`, which ends that silence only. */
function SilentAlert({ source, last, onServices }: { source: string; last: string; onServices: (services: Services) => void }) {
  const { t, formatTime } = useSettings();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  const stop = () => {
    setBusy(true);
    setFailed(false);
    api
      .stopAlert(source, last)
      // Once saved, a failed reading of the services is no failed save: the next one shows it.
      .then(() => api.services().then(onServices, () => {}), () => setFailed(true))
      .finally(() => setBusy(false));
  };

  return (
    <div className="mt-2 space-y-1">
      <p className="text-sm text-muted">{t("services.alert.last", { time: formatTime(last) })}</p>
      <button type="button" disabled={busy} onClick={stop} className={button}>
        {t("services.alert.stop")}
      </button>
      {failed && <p role="alert" className="text-minus">{t("services.alert.failed")}</p>}
    </div>
  );
}

/** The theme and the language, kept in localStorage by the settings context. */
function Preferences() {
  const { t, language, setLanguage, theme, setTheme } = useSettings();

  return (
    <div className="space-y-3">
      <Choice
        id="appearance"
        title={t("settings.appearance")}
        sub={t("settings.appearance.sub")}
        value={theme}
        onChange={setTheme}
        options={[
          { value: "light", label: t("theme.light"), icon: <ThemeIcon name="sun" /> },
          { value: "dark", label: t("theme.dark"), icon: <ThemeIcon name="moon" /> },
        ]}
      />
      <Choice
        id="language"
        title={t("settings.language")}
        sub={t("settings.language.sub")}
        value={language}
        onChange={setLanguage}
        options={[
          { value: "fr", label: t("language.fr"), lang: "fr" },
          { value: "en", label: t("language.en"), lang: "en" },
        ]}
      />
    </div>
  );
}

/** A titled block with one pill per option, the current one pressed. */
function Choice<T extends string>({
  id,
  title,
  sub,
  value,
  onChange,
  options,
}: {
  id: string;
  title: string;
  sub: string;
  value: T;
  onChange: (value: T) => void;
  options: { value: T; label: string; icon?: ReactNode; lang?: string }[];
}) {
  // Not a named region: the regions of this page are the services' categories.
  return (
    <section className="flex flex-wrap items-center justify-between gap-3 rounded-block border border-border bg-surface p-4">
      <div>
        <h2 id={id} className="text-xl font-semibold">
          {title}
        </h2>
        <p className="text-sm text-muted">{sub}</p>
      </div>
      <div role="group" aria-labelledby={id} className="flex flex-wrap gap-1 rounded-pill bg-raised p-1">
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            lang={option.lang}
            aria-pressed={option.value === value}
            onClick={() => onChange(option.value)}
            className={`inline-flex min-h-11 items-center gap-2 rounded-pill px-5 font-medium focus-visible:outline-2 focus-visible:outline-link ${
              option.value === value ? "blue-pill" : "text-muted hover:text-text"
            }`}
          >
            {option.icon}
            {option.label}
          </button>
        ))}
      </div>
    </section>
  );
}

function ThemeIcon({ name }: { name: "sun" | "moon" }) {
  return (
    <svg
      data-icon={name}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      className="size-5 shrink-0"
    >
      {name === "sun" ? (
        <>
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
        </>
      ) : (
        <path d="M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10z" />
      )}
    </svg>
  );
}
