"use strict";

// Each job has buttons that open a small form. Saving one sends JSON to /jobs/<id>/<action>.

function today() {
  const now = new Date();
  const pad = (number) => String(number).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

function showForm(card, action) {
  for (const form of card.querySelectorAll("form")) {
    form.hidden = form.dataset.action !== action;
  }
  for (const button of card.querySelectorAll("[data-open]")) {
    button.setAttribute("aria-expanded", String(button.dataset.open === action));
  }
  showResult(card, "", false);
  const form = action && card.querySelector(`form[data-action="${action}"]`);
  if (!form) return;
  const date = form.elements.applied_on;
  if (date) {
    date.value = date.max = date.dataset.initial = today();
  }
  form.querySelector("input:not([type=hidden]), button").focus();
}

function showResult(card, message, failed) {
  const result = card.querySelector(".result");
  result.textContent = message;
  result.classList.toggle("failed", failed);
}

async function save(card, form) {
  const body = Object.fromEntries(new FormData(form));
  // An untouched date is left out: the server uses today, or keeps a date already saved.
  if (body.applied_on === form.elements.applied_on?.dataset.initial) delete body.applied_on;

  const buttons = card.querySelectorAll("button");
  for (const button of buttons) button.disabled = true;
  let message = "Couldn't save. Check that `talent-radar web` and the database are running.";
  let saved = false;
  let download = null;
  try {
    const response = await fetch(`/jobs/${card.dataset.job}/${form.dataset.action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const answer = await response.json();
    message = answer.message;
    download = answer.download;
    saved = response.ok;
  } catch {
    // The server is down, or it failed without a JSON answer: keep the general message.
  }
  if (saved && form.dataset.action === "generate") {
    watch(card);
    return;
  }
  if (saved && download) {
    window.location.assign(download); // an attachment, so the page stays where it is
    await refresh(card, message, false);
    return;
  }
  if (saved) {
    for (const part of card.querySelectorAll("form, .actions")) part.remove();
    card.classList.add("done");
  } else {
    for (const button of buttons) button.disabled = false;
  }
  showResult(card, message, !saved);
  if (saved) card.querySelector(".result").focus({ preventScroll: true });
}

// Replaces a card with the server's current version of it.
async function refresh(card, message, failed) {
  // A resume can finish while I'm typing in another card, so don't take the focus from there.
  const focused = document.activeElement;
  const canFocus = focused === document.body || card.contains(focused);
  try {
    const response = await fetch(`/jobs/${card.dataset.job}/card`);
    if (!response.ok) throw new Error(String(response.status));
    const fresh = new DOMParser()
      .parseFromString(await response.text(), "text/html")
      .querySelector("article");
    card.replaceWith(fresh);
    showResult(fresh, message, failed);
    if (canFocus) fresh.querySelector(".result").focus({ preventScroll: true });
  } catch {
    showResult(card, `${message}. Reload the page to continue.`, failed);
  }
}

// Shows what the server is doing for a card until its resume is ready or has failed.
async function watch(card) {
  for (const form of card.querySelectorAll("form")) form.hidden = true;
  for (const button of card.querySelectorAll("button")) button.disabled = true;
  const result = card.querySelector(".result");
  result.classList.add("working");
  let misses = 0;
  for (;;) {
    let progress = null;
    try {
      const response = await fetch(`/jobs/${card.dataset.job}/progress`);
      if (response.ok) progress = await response.json();
    } catch {
      // Counted below: one missed answer isn't worth giving up for.
    }
    misses = progress ? 0 : misses + 1;
    if (misses === 5) {
      result.classList.remove("working");
      showResult(card, "Lost contact with the server. Check that `talent-radar web` is running, then reload.", true);
      return;
    }
    if (progress && !progress.active) {
      await refresh(card, progress.message, progress.failed);
      return;
    }
    if (progress && result.textContent !== `Resume: ${progress.message}…`) {
      showResult(card, `Resume: ${progress.message}…`, false);
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

for (const card of document.querySelectorAll("article[data-generating]")) watch(card);

document.addEventListener("click", (event) => {
  const card = event.target.closest("article");
  const open = event.target.closest("[data-open]");
  if (open) {
    const isOpen = open.getAttribute("aria-expanded") === "true";
    showForm(card, isOpen ? null : open.dataset.open);
  } else if (event.target.closest("[data-cancel]")) {
    const action = event.target.closest("form").dataset.action;
    showForm(card, null);
    card.querySelector(`[data-open="${action}"]`).focus();
  }
});

document.addEventListener("submit", (event) => {
  const card = event.target.closest("article");
  if (!card) return; // the score filter is an ordinary form
  event.preventDefault();
  save(card, event.target);
});
