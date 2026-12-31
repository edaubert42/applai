import { useState } from "react";
import { api, type Service, type Services } from "../api";
import { useSettings } from "./lib/settings";
import { button } from "./lib/styles";

/** How long the reloaded extension has to ask applAI for its pages before it is said not to answer. */
const ANSWER_MS = 10_000;

/** Ask the extension to reload itself: the page relays the message (extension/wake.js). */
export const reloadExtension = () => window.postMessage({ type: "applai-reload" }, window.location.origin);

/** `Sign in`, on the notice's card and the row of a site Chrome is signed out of: its sign-in page, in a new tab, where applAI types nothing. */
export function SignIn({ service }: { service: Service }) {
  const { t } = useSettings();
  if (!service.sign_in_url) return null;
  return (
    <a href={service.sign_in_url} target="_blank" rel="noopener noreferrer" className={`${button} mt-2`}>
      {t("services.sign_in")}
    </a>
  );
}

/**
 * The Reload button of the extension's row when its hint is reload_extension, on its notice's card and on
 * Settings. A click posts a reload to the page's own window (extension/wake.js relays it, the background reloads the
 * extension from its folder), then asks /api/services again 10 s later and hands the answer to onServices: still not
 * connected then, the row says the extension did not answer. It sends nothing and fills nothing (ADR 0003).
 * onWaiting hears when that wait starts and ends, even once the button is gone from the page.
 */
export default function ReloadExtension({
  service,
  onServices,
  onWaiting,
}: {
  service: Service;
  onServices: (services: Services) => void;
  onWaiting?: (waiting: boolean) => void;
}) {
  const { t } = useSettings();
  const [waiting, setWaiting] = useState(false);
  const [answer, setAnswer] = useState<"none" | "asked" | "failed">("none");
  if (service.id !== "extension" || service.hint !== "reload_extension") return null;

  const wait = (next: boolean) => {
    setWaiting(next);
    onWaiting?.(next);
  };
  const reload = () => {
    reloadExtension();
    wait(true);
    setAnswer("none");
    setTimeout(() => {
      api
        .services()
        .then(
          (next) => {
            onServices(next);
            setAnswer("asked");
          },
          () => setAnswer("failed"),
        )
        .finally(() => wait(false));
    }, ANSWER_MS);
  };

  return (
    <div className="mt-2 space-y-1">
      <button type="button" disabled={waiting} onClick={reload} className={button}>
        {t("services.reload")}
      </button>
      {answer === "asked" && !service.connected && <p className="text-minus">{t("services.reload.silent")}</p>}
      {answer === "failed" && <p role="alert" className="text-minus">{t("settings.error")}</p>}
    </div>
  );
}
