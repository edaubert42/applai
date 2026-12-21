// The worker's calls to applAI: the extension's version in a header, and the reload when applAI ships a newer one (src/applai/chrome/extension.py).
export const APPLAI = "http://127.0.0.1:8000"; // applai serve's address
const VERSION_HEADER = "X-ApplAI-Extension";
const SHIPPED_HEADER = "X-ApplAI-Shipped-Extension"; // the version in applAI's extension/manifest.json
const RELOADED_FOR = "reloaded-for"; // chrome.storage.local: the shipped version it last reloaded for

export async function applaiFetch(fetch, browser, path, options = {}) {
  const version = browser?.runtime?.getManifest?.()?.version;
  const headers = { ...options.headers, ...(version ? { [VERSION_HEADER]: version } : {}) };
  const answer = await fetch(`${APPLAI}${path}`, Object.keys(headers).length ? { ...options, headers } : options);
  await reloadIfOutdated(answer, version, browser);
  return answer;
}

const numbers = (version) => (/^\d+(\.\d+)*$/.test(version ?? "") ? version.split(".").map(Number) : null);

function olderThan(a, b) {
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) < (b[i] ?? 0);
  }
  return false;
}

const reloading = new Set(); // the browsers whose answers are being checked: calls together reload once

// applai serve copies extension/ into the folder Chrome loads from; an extension older than the
// version applAI says it ships reloads from that folder, once per shipped version: when the copy
// failed, the same version comes again and the extension stays as it is, no loop.
async function reloadIfOutdated(answer, version, browser) {
  const shipped = answer?.headers?.get?.(SHIPPED_HEADER);
  const mine = numbers(version), newer = numbers(shipped);
  if (!mine || !newer || !olderThan(mine, newer) || !browser?.runtime?.reload || reloading.has(browser)) return;
  reloading.add(browser);
  try {
    const kept = await browser.storage.local.get(RELOADED_FOR);
    if (kept[RELOADED_FOR] === shipped) return;
    await browser.storage.local.set({ [RELOADED_FOR]: shipped }); // before the reload: it ends this worker
    browser.runtime.reload();
  } catch {
    // The version could not be kept: reloading again and again is worse than staying as it is.
  } finally {
    reloading.delete(browser);
  }
}

export async function send(fetch, browser, path, body) {
  try {
    return await applaiFetch(fetch, browser, path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    return null; // applAI stopped meanwhile: it asks for it again
  }
}
