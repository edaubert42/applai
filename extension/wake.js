// A content script on applAI's own page (manifest: http://127.0.0.1/*). When the candidate asks for a
// fill, or a tab with « Intéressé », the page posts a wake to its own window and this relays it to the
// worker, which runs a round of fills, and opens the tabs asked for, at once instead of at its next alarm.
// As an application starts the page also posts a panel, in the click: the worker opens the side panel.
// When the candidate presses Relancer, the page posts a reload, relayed the same way, and the background
// reloads the extension. At its own load, and when the page says it stored a change of language, it tells
// the worker which one: the type says it. No message carries data nor can do anything else; nothing is
// sent (ADR 0003). Classic script: no import, no export.
function relay(type) {
  try {
    chrome.runtime.sendMessage({ type }).catch(() => { /* the alarm still starts the fill */ });
  } catch {
    // After the extension reloaded, this script is orphaned and sendMessage throws: it reaches nothing. A reload
    // then reloads the page, where the new script takes over; a wake is dropped, the alarm still starts the fill.
    if (type === "applai-reload") window.location.reload();
  }
}

// The language as applAI's settings store it: none, or an unknown one, is not sent.
function relayLanguage() {
  const language = window.localStorage.getItem("applai.language");
  if (language === "fr" || language === "en") relay(`applai-language-${language}`);
}

window.addEventListener("message", (event) => {
  if (event.source !== window || event.origin !== window.location.origin) return;
  if (Object.keys(event.data ?? {}).join() !== "type") return;
  if (event.data.type === "applai-language") relayLanguage();
  else if (["applai-wake", "applai-reload", "applai-panel"].includes(event.data.type)) relay(event.data.type);
});
relayLanguage();
