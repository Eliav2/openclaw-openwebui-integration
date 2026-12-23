// Inside the isolated composer closure, after the version guard.
const digest = "__PREVIEW_DIGEST__";
// Reload discarded the mounted layers, not their same-document entries.
// Never traverse an entry copied to a different chat by the host router.
if (!window.__clawCheckedReload) {
  window.__clawCheckedReload = true;
  const saved = history.state;
  if (
    performance.getEntriesByType("navigation")[0]?.type === "reload" &&
    saved?.clawRoot &&
    saved.clawUrl === location.href
  )
    history.go(saved.clawDetail ? -2 : -1);
}
function ensureUI() {
  const cached = window.__clawPreviewBuild;
  if (cached?.digest === digest) return cached.ready;
  const slot = { digest, protocol: 1 };
  slot.ready = (async () => {
    const model =
      state.dispatchModel ||
      state.models[currentChatId()] ||
      state.prefixes[0] + "default";
    const r = await fetch("/api/chat/actions/" + CFG.actionId, {
      method: "POST",
      headers: actionHeaders(),
      body: JSON.stringify({
        mode: "preview-ui",
        chat_id: currentChatId(),
        model,
        id: "preview-ui",
        session_id: state.sessionId,
      }),
    });
    if (!r.ok) throw Error("Could not load Status");
    const { code } = await r.json();
    const bytes = await crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(code),
    );
    if (
      Array.from(new Uint8Array(bytes), (b) =>
        b.toString(16).padStart(2, "0"),
      ).join("") !== digest
    )
      throw Error("Status version changed. Reload the page.");
    let url;
    try {
      url = URL.createObjectURL(
        new Blob([code, "\nexport default ClawPreview;"], {
          type: "text/javascript",
        }),
      );
      return (await import(url)).default;
    } catch (error) {
      // Same execution policy as stock Chat.svelte's execute event. Never
      // compile unverified bytes or retry a module initialization error.
      if (!(error instanceof TypeError)) throw error;
      return new Function(code + "\nreturn ClawPreview;")();
    } finally {
      if (url) URL.revokeObjectURL(url);
    }
  })()
    .then((ui) => ({
      ...ui,
      open(identity, version) {
        if (version === digest || !identity.openId) return ui.open(identity);
        // Older Actions call open without a version. Ignore a late reply.
        const pending = window.__openclawComposerBtn?.opening();
        if (pending?.valid() && pending.id === identity.openId) {
          pending.close();
          toast("Status changed. Reload the page.");
        }
      },
    }))
    .catch((error) => {
      if (window.__clawPreviewBuild === slot) delete window.__clawPreviewBuild;
      throw error;
    });
  window.__clawPreviewBuild = slot;
  return slot.ready;
}
function preload() {
  const load = () => {
    if (!state.dead) ensureUI().catch(() => {});
  };
  if (window.requestIdleCallback)
    window.requestIdleCallback(load, { timeout: 1500 });
  else setTimeout(load, 0);
}
if (document.readyState === "loading")
  document.addEventListener("DOMContentLoaded", preload, { once: true });
else preload();

function beginOpen(chatId, button) {
  state.opening?.close();
  const opacity = button?.style.opacity;
  function markBusy() {
    if (!button) return;
    button.setAttribute("aria-busy", "true");
    button.style.opacity = "0.5";
  }
  function clearBusy() {
    if (!button) return;
    button.removeAttribute("aria-busy");
    button.style.opacity = opacity;
  }
  const root = document.createElement("div");
  document.body.append(root);
  let timer;
  const opening = { chatId, root, close, valid, accept, accepted: false };
  function valid() {
    return (
      state.opening === opening &&
      currentChatId() === chatId &&
      root.isConnected
    );
  }
  function close() {
    if (state.opening !== opening) return;
    clearTimeout(timer);
    clearBusy();
    state.opening = null;
    if (opening.dismiss) opening.dismiss();
    else root.remove();
  }
  function accept(identity) {
    if (
      !valid() ||
      opening.accepted ||
      identity.openId !== opening.id ||
      identity.chatId !== chatId
    )
      return null;
    clearTimeout(timer);
    opening.accepted = true;
    return root;
  }
  opening.send = async (body) => {
    if (!valid()) return;
    markBusy();
    const ui = await ensureUI();
    if (!valid()) return;
    function attempt() {
      if (!valid() || opening.accepted) return;
      const id = (opening.id = crypto.randomUUID());
      const session = opening.session;
      session.message = "";
      clearTimeout(timer);
      timer = setTimeout(
        () =>
          failedOpen(opening, Error("Status is taking longer than expected.")),
        8000,
      );
      postAction({ ...body, open_id: id }).catch((err) => {
        if (id === opening.id) failedOpen(opening, err);
      });
    }
    clearBusy();
    opening.session = ui.loading(root, chatId, close, attempt);
    opening.dismiss = window.__openclawStatus.closeDialog;
    attempt();
  };
  state.opening = opening;
  return opening;
}
function sendOpen(opening, body) {
  if (!body) throw Error("This chat has no OpenClaw message yet");
  return opening.send(body);
}
function failedOpen(opening, err) {
  if (!opening.valid() || opening.accepted) return;
  if (opening.session)
    opening.session.message = err.message || "Could not load Status.";
  else {
    opening.close();
    toast(String(err));
  }
}
