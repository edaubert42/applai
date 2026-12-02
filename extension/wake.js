// A content script on ApplAI's own page (manifest: http://127.0.0.1/*). When the candidate asks for a
// fill, the page posts a wake to its own window and this relays it to the background, which then runs
// a round of fills at once instead of at its next alarm. When the candidate presses Relancer, the page
// posts a reload, relayed the same way, and the background reloads the extension. Neither message
// carries data nor can do anything else; nothing is sent (ADR 0003). Classic script: no import, no export.
window.addEventListener("message", (event) => {
  if (event.source !== window || event.origin !== window.location.origin) return;
  if (Object.keys(event.data ?? {}).join() !== "type") return;
  if (event.data.type !== "applai-wake" && event.data.type !== "applai-reload") return;
  chrome.runtime.sendMessage({ type: event.data.type }).catch(() => { /* the alarm still starts the fill */ });
});
