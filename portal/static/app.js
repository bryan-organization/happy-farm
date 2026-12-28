"use strict";

// Asks before a button does something, in a box of the page itself: browsers inside other apps often
// do not show window.confirm. On the document, so it also works for parts that were replaced.
let changed = false;
let sending = false;
document.addEventListener("submit", (event) => {
  if (event.target.method === "dialog") return;
  const form = event.target;
  if (form.dataset.confirm && !form.dataset.sure) {
    event.preventDefault();
    const box = document.getElementById("confirm");
    box.querySelector("p").textContent = form.dataset.confirm;
    box.returnValue = "";
    sending = true;  // no refresh while the box is open, it would replace the form
    box.addEventListener("close", () => {
      sending = false;
      if (box.returnValue !== "yes") return;
      form.dataset.sure = "1";
      form.requestSubmit();
    }, { once: true });
    box.showModal();
    return;
  }
  changed = false;
  sending = true;
  for (const button of form.querySelectorAll("button")) {
    button.disabled = true;  // the check takes a few seconds
    button.textContent = "等等…";
  }
});

// Settings that were not saved
document.addEventListener("input", (event) => {
  if (event.target.closest("[data-guard]")) changed = true;
});
window.addEventListener("beforeunload", (event) => {
  if (changed) event.preventDefault();
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const source = document.getElementById(button.dataset.copy);
  let done = false;
  try {
    await navigator.clipboard.writeText(source.textContent);
    done = true;
  } catch {
    // Browsers only allow the above with https or on the PC itself
    window.getSelection().selectAllChildren(source);
    done = document.execCommand("copy");
  }
  button.textContent = done ? "已複製" : "複製唔到，請自己揀文字";
  if (done) window.getSelection().removeAllRanges();
});

// Keeps the page up to date. The menu with the bots is only on wide screens
async function refresh() {
  const parts = [...document.querySelectorAll("#live, #menu")].filter((part) => part.offsetParent);
  if (!parts.length || document.hidden || sending) return;
  try {
    const answer = await fetch(location.href);
    if (answer.redirected) return location.reload();  // has to log in again
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    for (const part of parts) {
      const fresh = page.getElementById(part.id);
      if (fresh && fresh.innerHTML !== part.innerHTML) part.innerHTML = fresh.innerHTML;
    }
  } catch {
    // The portal is closed or the network is away, try again later
  }
}
setInterval(refresh, 5000);
document.addEventListener("visibilitychange", refresh);
