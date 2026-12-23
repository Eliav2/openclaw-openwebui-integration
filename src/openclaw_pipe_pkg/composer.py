# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built artifacts directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Composer "Status" button.
#
# OWUI 0.12 has no hook for composer buttons, so an `execute` event installs
# one. Chat.svelte runs it only if its chat_id is the shown chat and its
# message_id is in that tab's history. The snippet is idempotent and
# versioned, keeps the button alive with a debounced MutationObserver, shows
# it only on chats of this Pipe's models, and on click POSTs to the Status
# Action. It also takes over the toolbar's "OpenClaw Status" button, since
# OWUI's handler uploads and saves the whole chat (8 s on a 14 MB chat).
# The button moves out of the chip row when it does not fit, as that row
# scrolls (OWUI 0.13's Model controls button narrows it on phones).
#
# Delivered by the Status Action, at each Pipe turn, and by the composer
# watcher when a socket opens a Pipe chat. The watcher targets the latest
# *user* message: OWUI writes the targeted message back after running the
# code, and a user message never streams, so no reply gets clobbered.
# ---------------------------------------------------------------------------

_COMPOSER_BUTTON_VERSION = "16"

# Status Action id (install_action.py FUNCTION_ID) and the default Pipe id;
# a Pipe under another id adds its own prefixes.
_COMPOSER_ACTION_ID = "openclaw_status_action"
_COMPOSER_DEFAULT_MODEL_PREFIX = "openclaw_gateway."

# The alt text of the removed Thinking filter's chip: while a user still has
# that filter installed, the button follows it.
_COMPOSER_THINKING_CHIP_LABEL = "OpenClaw Thinking"

_COMPOSER_BUTTON_JS_TEMPLATE = r"""
(function () {
  const CFG = __OPENCLAW_COMPOSER_CONFIG__; CFG.version += '-__STATUS_SHA256__';
  const KEY = '__openclawComposerBtn';
  // Kept across a replacement of this script: a click in flight still finds its page.
  let keptPageId = null;
  try {
    const prev = window[KEY];
    keptPageId = window.__openclawPageId || null;
    if (prev && prev.version === CFG.version) {
      if (typeof prev.configure === 'function') prev.configure(CFG);
      return;
    }
    if (prev && typeof prev.teardown === 'function') {
      try { prev.teardown(); } catch (e) { /* the old copy is going away anyway */ }
    }
  } catch (e) {
    console.warn('[openclaw-composer] guard failed', e);
    return;
  }

  const BTN_ID = 'openclaw-composer-status-button';
  // A chat that is not OpenClaw is looked at again after this long (its model
  // can be switched); an OpenClaw chat stays OpenClaw for the page lifetime.
  const NEGATIVE_TTL_MS = 600000;
  // The Action's light lookup of a chat's models and target message (action.py CHAT_INFO_MODE).
  const CHAT_INFO_MODE = 'chat-info';
  // Re-inserting the button more often than this means something keeps
  // removing it (a layout this snippet does not understand): give up.
  const LOOP_LIMIT = 20;
  const LOOP_WINDOW_MS = 10000;
  // How often the page's path is compared with the one the button was last placed for.
  const PATH_POLL_MS = 500;
  // A crab claw (ELI-231): an open pincer with a tooth on each finger and a
  // wrist, in Heroicons' outline style (24x24, round caps), for "Claw".
  const CLAW_PATH = 'M6.3 14.6C4.6 11.7 5.7 7.1 8.7 4.6C10.8 2.8 13.4 2.3 15.6 3.1C14.3 3.7 13.4 4.4 13 5.3L13.9 6.5L12 6.9C11.6 7.5 11.3 8.1 11.2 8.7C11.1 11 12.7 12.9 15.1 12.7C16.4 12.5 17.3 11.9 17.8 11.1L17.1 10L18.6 9.7C18.6 9.2 18.6 8.7 18.5 8.2C20.5 10.2 20.6 13.4 18.9 15.8C17.1 18.3 14.2 18.8 11.6 17.8C9.5 17 7.5 16.1 6.3 14.6ZM7.8 16L5.4 19.6L9.1 21.1L11 17.6';

  const state = {
    prefixes: [],
    // Informational only: the Action does not use it for the status path.
    sessionId: null,
    // This page's own id, sent with every Status request: the dialog opens
    // on this page only, not on the user's other pages (ELI-600).
    pageId: keptPageId || (Math.random().toString(36).slice(2) + Date.now().toString(36)),
    cache: {},
    // chat id -> its model, from the deliveries.
    models: {},
    // An OpenClaw model of the Pipe's, to address the Action's chat-info lookup with (ELI-628).
    dispatchModel: null,
    inflight: {},
    observer: null,
    timer: null,
    // The page's path when ensure() last ran, and the poll that notices a later
    // one, or a button that is no longer on screen (a folder tab switch changes a
    // pane's class and the URL, no element is added or removed, so the
    // MutationObserver stays quiet: ELI-582).
    lastPath: null,
    poll: null,
    opening: null,
    inserts: [],
    // The window width at which the button last did not fit in the chip row;
    // up to that width it sits in the left group instead.
    narrowAt: 0,
    resizeObserver: null,
    watched: null,
    warned: {},
    dead: false,
  };

  function warnOnce(tag, err) {
    if (state.warned[tag]) return;
    state.warned[tag] = true;
    try { console.warn('[openclaw-composer] ' + tag, err); } catch (e) { /* no console */ }
  }

  function configure(cfg) {
    (cfg.modelPrefixes || []).forEach(function (p) {
      if (typeof p === 'string' && p && state.prefixes.indexOf(p) === -1) state.prefixes.push(p);
    });
    if (cfg.sessionId) state.sessionId = cfg.sessionId;
    if (typeof cfg.dispatchModel === 'string' && cfg.dispatchModel) state.dispatchModel = cfg.dispatchModel;
    // A delivery names the chat it was sent for, and is only ever sent for
    // an OpenClaw chat, so that chat needs no lookup.
    if (typeof cfg.chatId === 'string' && cfg.chatId) {
      state.cache[cfg.chatId] = { ok: true, vouched: true, at: Date.now() };
      if (typeof cfg.chatModel === 'string' && cfg.chatModel) state.models[cfg.chatId] = cfg.chatModel;
    }
    schedule();
  }

  function actionHeaders() {
    const headers = { 'Content-Type': 'application/json' };
    try {
      const token = localStorage.getItem('token');
      if (token) headers.Authorization = 'Bearer ' + token;
    } catch (_) { /* same-origin cookie */ }
    return headers;
  }

  function currentChatId() {
    const m = /^\/c\/([^\/?#]+)\/?$/.exec(location.pathname);
    if (!m) return null;
    const id = decodeURIComponent(m[1]);
    // Temporary chats are never saved, so there is nothing to look up.
    if (id.indexOf('local:') === 0) return null;
    return id;
  }

  function isOpenclawModel(id) {
    return typeof id === 'string' && state.prefixes.some(function (p) { return id.indexOf(p) === 0; });
  }

  // The chat's OpenClaw model, from the Action's chat-info answer.
  function chatModel(info) {
    const candidates = (info && Array.isArray(info.models)) ? info.models : [];
    for (let i = 0; i < candidates.length; i++) {
      if (isOpenclawModel(candidates[i])) return candidates[i];
    }
    return null;
  }

  // The message a toolbar button belongs to: Open WebUI renders each message
  // in a `message-<id>` element.
  function messageIdOf(el) {
    const m = el && el.closest('[id^="message-"]');
    return m ? m.id.slice('message-'.length) : null;
  }

  // The chat's own messages on screen. A side chat's panel (Open WebUI 0.13.2)
  // renders its messages after them, in its own container. In a folder's tab
  // view each chat is a pane (`[data-chat-id]`) around its own composer, and
  // `messages-container` is the folder's own chat pane, hidden while a chat tab
  // is open: read the pane the button sits in (ELI-576).
  function chatMessages(sel) {
    const c = composerRow();
    const pane = c ? c.form.closest('[data-chat-id]') : null;
    if (pane) {
      return (pane.querySelector('[id="messages-container"]') || pane.querySelector('[id^="note-messages-"]') || pane)
        .querySelectorAll(sel);
    }
    return (document.getElementById('messages-container') || document).querySelectorAll(sel);
  }

  // The latest user message on screen: the current branch's, as rendered.
  function latestUserMessageId() {
    const users = chatMessages('.chat-user');
    return users.length ? messageIdOf(users[users.length - 1]) : null;
  }

  function postAction(body) {
    return fetch('/api/chat/actions/' + CFG.actionId, {
      method: 'POST',
      headers: actionHeaders(),
      body: JSON.stringify(Object.assign({ page_id: state.pageId }, body)),
    }).then(function (r) {
      if (r && !r.ok) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          throw new Error((j && j.detail) || ('HTTP ' + r.status));
        });
      }
    });
  }

  // The model a reply was written by, from its avatar: Open WebUI renders it
  // as `/models/model/profile/image?id=<model id>` inside the message.
  function avatarModelOf(el) {
    const img = el && el.querySelector('img[src*="/models/model/profile/image?id="]');
    if (!img) return null;
    try {
      return new URL(img.getAttribute('src'), location.origin).searchParams.get('id');
    } catch (e) {
      return null;
    }
  }

  function modelOfMessage(el) {
    const id = avatarModelOf(el);
    return isOpenclawModel(id) ? id : null;
  }

  // The newest reply's model on screen.
  function latestReplyModel() {
    const replies = chatMessages('.chat-assistant');
    const el = replies.length ? replies[replies.length - 1].closest('[id^="message-"]') : null;
    return modelOfMessage(el);
  }

  // The body from what the page has, or null when it lacks the model or a
  // message (then the chat is read). `model`: the page's own reading of it,
  // for a chat no delivery has named yet.
  function bodyFromPage(chatId, messageId, model) {
    model = state.models[chatId] || model;
    if (!model || !messageId) return null;
    return { model: model, chat_id: chatId, id: messageId, session_id: state.sessionId || 'openclaw-composer' };
  }

  // The chat's models and the message the dialog targets, asked of the Action
  // (mode chat-info: a few hundred bytes), never of Open WebUI's chat read:
  // that is the whole chat, megabytes for a long one (ELI-628). The Action is
  // addressed with an OpenClaw model of the Pipe's, whatever the chat's.
  function chatInfo(chatId) {
    const model = state.models[chatId] || state.dispatchModel
      || (state.prefixes.length ? state.prefixes[0] + 'default' : null);
    if (!model) return Promise.reject(new Error('no OpenClaw model to ask'));
    return fetch('/api/chat/actions/' + CFG.actionId, {
      method: 'POST',
      headers: actionHeaders(),
      body: JSON.stringify({ mode: CHAT_INFO_MODE, model: model, chat_id: chatId, id: CHAT_INFO_MODE,
                             session_id: state.sessionId || 'openclaw-composer', page_id: state.pageId }),
    }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (info) {
      if (!info || info.status !== 'ok') throw new Error((info && info.detail) || 'no chat info');
      return info;
    });
  }

  // The body when the chat-info lookup itself failed (a network blip, a 5xx): Status still opens, through our own small POST
  // (the Action reads the chat server-side). Never Open WebUI's native handler: it uploads every message of the chat
  // (open-webui#32658), what ELI-628 removed. null when the page knows no model or message to address it with.
  function fallbackBody(chatId, messageId) {
    const model = state.models[chatId] || state.dispatchModel
      || (state.prefixes.length ? state.prefixes[0] + 'default' : null);
    messageId = messageId || latestUserMessageId();
    if (!model || !messageId) return null;
    return { model: model, chat_id: chatId, id: messageId, session_id: state.sessionId || 'openclaw-composer' };
  }

  function classify(chatId) {
    if (state.inflight[chatId]) return;
    state.inflight[chatId] = true;
    chatInfo(chatId).then(function (info) {
      const prev = state.cache[chatId];
      if (prev && prev.vouched) return;
      state.cache[chatId] = { ok: !!chatModel(info), at: Date.now() };
    }, function () {
      const prev = state.cache[chatId];
      if (prev && prev.vouched) return;
      state.cache[chatId] = { ok: false, at: Date.now() };
    }).then(function () {
      delete state.inflight[chatId];
      schedule();
    });
  }

  function toast(text) {
    try {
      const dark = document.documentElement.classList.contains('dark');
      const el = document.createElement('div');
      el.setAttribute('role', 'status');
      el.textContent = text;
      el.style.cssText = 'position:fixed;top:16px;left:50%;transform:translateX(-50%);'
        + 'z-index:10001;max-width:min(420px,90vw);padding:10px 14px;border-radius:12px;'
        + 'font-size:13px;line-height:1.4;box-shadow:0 4px 16px rgba(0,0,0,0.18);';
      el.style.background = dark ? '#1f2937' : '#ffffff';
      el.style.color = dark ? '#f3f4f6' : '#111827';
      el.style.border = '1px solid ' + (dark ? '#374151' : '#e5e7eb');
      document.body.appendChild(el);
      setTimeout(function () { el.remove(); }, 4000);
    } catch (e) {
      warnOnce('toast failed', text);
    }
  }

  // The POST body the Status Action receives. Same shape as the dialog's own
  // Compact button, minus `mode`, so the Action takes its normal status path.
  function actionBody(chatId, info, messageId) {
    let model = chatModel(info);
    const entry = state.cache[chatId];
    if (!model && entry && entry.vouched && info && Array.isArray(info.models) && typeof info.models[0] === 'string') {
      // A workspace model built on an OpenClaw model: its id has none of the
      // Pipe's prefixes, but the Pipe itself vouched for this chat.
      model = info.models[0];
    }
    messageId = messageId || (info && info.messageId);
    if (!model || !messageId) return null;
    return {
      model: model,
      chat_id: chatId,
      id: messageId,
      session_id: state.sessionId || 'openclaw-composer',
    };
  }

// Inside the composer closure, after the version guard.
const digest = "__STATUS_SHA256__";
function statusCopy(key) {
  let locale = document.documentElement.lang;
  try { locale = localStorage.getItem("locale") || locale; } catch {}
  return CFG.statusCopy[key][/^he(?:-|$)/i.test(locale) ? "he" : "en"];
}
// Reload discarded the mounted layers, not their same-document entries.
// Never traverse an entry copied to a different chat by the host router.
if (!window.__clawCheckedReload) {
  window.__clawCheckedReload = true;
  // Stock OWUI replaces history.state during startup. Navigation entry
  // keys survive reload and replaceState but not a new same-URL push.
  const slot = "openclaw.status.reload";
  const depth = () => {
    const saved = history.state;
    return saved?.clawRoot && saved.clawUrl === location.href ? (saved.clawDetail ? 2 : 1) : 0;
  };
  window.addEventListener("pagehide", () => {
    try {
      sessionStorage.removeItem(slot);
      const key = window.navigation?.currentEntry?.key;
      if (key && depth()) sessionStorage.setItem(slot, JSON.stringify([key, depth()]));
    } catch { /* storage disabled: rely on the host preserving state */ }
  });
  let layers = depth();
  try {
    const raw = sessionStorage.getItem(slot);
    sessionStorage.removeItem(slot);
    if (raw && !layers) {
      const [key, count] = JSON.parse(raw);
      const nav = window.navigation;
      const current = nav?.currentEntry;
      if (key && current?.key === key && (count === 1 || count === 2) &&
          nav.entries()[current.index - count]?.url === location.href)
        layers = count;
    }
  } catch { /* invalid or unavailable storage */ }
  if (layers && performance.getEntriesByType("navigation")[0]?.type === "reload")
    history.go(-layers);
}
const uid = () => crypto.randomUUID?.() ?? "10000000-1000-4000-8000-100000000000".replace(/[018]/g, c => (+c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> +c / 4).toString(16));
function ensureUI(background = false) {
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
      signal: AbortSignal.timeout(20000),
      priority: background ? "low" : "auto",
      headers: actionHeaders(),
      body: JSON.stringify({
        mode: "preview-ui",
        chat_id: currentChatId(),
        model,
        id: "preview-ui",
        session_id: state.sessionId,
      }),
    });
    if (!r.ok) throw Error(statusCopy("reload"));
    const { code, digest: served } = await r.json();
    // Plain http has no crypto.subtle: the version the Action names decides there.
    if (!crypto.subtle && served !== digest) throw Error(statusCopy("changed"));
    const bytes = crypto.subtle && await crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(code),
    );
    if (
      bytes && Array.from(new Uint8Array(bytes), (b) =>
        b.toString(16).padStart(2, "0"),
      ).join("") !== digest
    )
      throw Error(statusCopy("changed"));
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
          toast(statusCopy("changed"));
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
  // No idle deadline: never force this download onto a busy chat startup.
  // Without idle callbacks the first tap loads the same verified bundle.
  if (!window.requestIdleCallback || !window.requestAnimationFrame) return;
  window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
    window.requestIdleCallback(() => {
      if (!state.dead && !document.hidden && !state.opening)
        ensureUI(true).catch(() => {});
    });
  }));
}
if (document.readyState === "complete") preload();
else window.addEventListener("load", preload, { once: true });

function beginOpen(chatId, button) {
  state.opening?.close();
  const messageHost = button?.closest?.('[id^="message-"]')?.id;
  function trigger() {
    if (currentChatId() !== chatId) return null;
    if (button?.isConnected) return button;
    if (messageHost)
      return document.getElementById(messageHost)?.querySelector('button[aria-label="OpenClaw Status"]');
    return document.getElementById(BTN_ID);
  }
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
      const id = (opening.id = uid());
      const session = opening.session;
      session.message = "";
      clearTimeout(timer);
      timer = setTimeout(
        () =>
          failedOpen(opening, Error(statusCopy("slow"))),
        8000,
      );
      postAction({ ...body, open_id: id }).catch((err) => {
        if (id === opening.id) failedOpen(opening, err);
      });
    }
    clearBusy();
    opening.session = ui.loading(root, chatId, close, attempt, trigger);
    opening.dismiss = window.__openclawStatus.closeDialog;
    attempt();
  };
  state.opening = opening;
  return opening;
}
function sendOpen(opening, body) {
  if (!body) throw Error(statusCopy("no_message"));
  return opening.send(body);
}
function failedOpen(opening, err) {
  if (!opening.valid() || opening.accepted) return;
  if (opening.session)
    opening.session.message = err.message || "Could not load Status.";
  else {
    opening.close();
    toast(err instanceof Error && err.message === statusCopy("changed") ? err.message : statusCopy("reload"));
  }
}

  function openStatus(btn) {
    const chatId = currentChatId();
    if (!chatId) return;
    const opening = beginOpen(chatId, btn);
    const known = bodyFromPage(chatId, latestUserMessageId(), latestReplyModel());
    (known ? Promise.resolve(known) : chatInfo(chatId).then(function (info) {
      return actionBody(chatId, info);
    }, function (err) {
      const body = fallbackBody(chatId, null);
      if (!body) throw err;
      return body;
    })).then(body => sendOpen(opening, body)).catch(err => failedOpen(opening, err));
  }

  // Capture phase, so it runs before Open WebUI's own click handler on the
  // button and can stop it.
  let passThrough = false;
  function onToolbarClick(e) {
    const btn = e.target && e.target.closest && e.target.closest('button[aria-label="OpenClaw Status"]');
    const chatId = btn ? currentChatId() : null;
    const message = btn ? btn.closest('[id^="message-"]') : null;
    if (!chatId || passThrough) return;
    const body = bodyFromPage(chatId, messageIdOf(btn), modelOfMessage(message));
    if (body) {
      e.preventDefault();
      e.stopImmediatePropagation();
      const opening = beginOpen(chatId, btn);
      sendOpen(opening, body).catch(err => failedOpen(opening, err));
      return;
    }
    // The page does not know the model (no delivery for this chat yet, no avatar
    // of ours). Another model's message, or a chat already known not to be ours,
    // is Open WebUI's. Otherwise ask the Action, not the chat: Open WebUI's own
    // handler uploads every message of the chat (open-webui#32658), ELI-628.
    const known = state.cache[chatId];
    const avatar = avatarModelOf(message);
    if ((avatar && !isOpenclawModel(avatar)) || (known && !known.ok)) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    const opening = beginOpen(chatId, btn);
    chatInfo(chatId).then(function (info) {
      if (!opening.valid()) return;
      const own = actionBody(chatId, info, messageIdOf(btn));
      if (own) return sendOpen(opening, own);
      opening.close();
      // Not an OpenClaw chat after all: Open WebUI's handler, as if we had not been here.
      state.cache[chatId] = { ok: false, at: Date.now() };
      passThrough = true;
      try { btn.click(); } finally { passThrough = false; }
    }, function (err) {
      // The lookup failed, not the Status request: open Status from what the page knows. Not the native handler (see fallbackBody).
      const own = fallbackBody(chatId, messageIdOf(btn));
      if (!own) throw err;
      console.warn('[openclaw-composer] chat info failed, opening status anyway', err);
      return sendOpen(opening, own);
    }).catch(err => failedOpen(opening, err));
  }

  function makeButton() {
    const b = document.createElement('button');
    b.type = 'button';
    b.id = BTN_ID;
    // Shown as "Claw" (ELI-202); the aria-label keeps its old name, which the
    // page scripts and the tests find the button by.
    b.title = 'Claw';
    b.setAttribute('aria-label', 'OpenClaw status');
    b.dataset.openclawVersion = CFG.version;
    b.className = 'p-[0.375rem] flex gap-1 items-center text-sm rounded-full '
      + 'transition-colors duration-300 focus:outline-hidden shrink-0 '
      + 'bg-transparent text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800';
    b.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" '
      + 'stroke-width="1.75" stroke="currentColor" aria-hidden="true" class="size-4">'
      + '<path stroke-linecap="round" stroke-linejoin="round" d="' + CLAW_PATH + '"/></svg>'
      // Icon-only below `sm`, like Open WebUI's own composer chips: at phone
      // width the chip row's overflow cut the label to "Stat" (ELI-123). The
      // title and aria-label still name it. Both classes ship in Open WebUI's CSS.
      + '<span class="pr-0.5 hidden sm:inline">Claw</span>';
    b.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      openStatus(b);
    });
    return b;
  }

  // {parent, after}: insert right after `after` inside `parent`, or at the end
  // of `parent` when `after` is null. null when no known anchor is on screen.
  // The composer's button row: [left group: More (+), and up to Open WebUI
  // 0.13.0 Integrations] [chip row, scrolls] [model, send]. 0.13.1 moved
  // Integrations into the + menu, so the row is found from the + button and
  // known by its shape. A channel's composer keeps its + inside the row's
  // flex-1 group: that is not a chat composer.
  // The element with this id that is on screen. OWUI's folder tabs view (0.13.4 and later) mounts
  // one composer per pane with the same ids, and the folder's own chat pane comes first in the page and is hidden
  // while a chat tab is open, so getElementById would hand back that hidden composer (ELI-576).
  // With several on screen (split panes) the one in the open chat's pane wins. Nothing on screen:
  // none. A page with a single one (every other layout) is answered by getElementById, as before.
  function composerEl(id) {
    const all = document.querySelectorAll('[id="' + id + '"]');
    if (all.length < 2) return document.getElementById(id);
    const chatId = currentChatId();
    let shown = null;
    for (let i = 0; i < all.length; i++) {
      const el = all[i];
      if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) continue;
      const pane = el.closest('[data-chat-id]');
      if (pane && chatId && pane.dataset.chatId === chatId) return el;
      shown = shown || el;
    }
    return shown;
  }

  function composerRow() {
    const integ = composerEl('input-menu-button') || composerEl('integration-menu-button');
    const form = integ ? integ.closest('form') : null;
    const row = integ ? integ.closest('div.justify-between') : null;
    if (!form || !row || !form.contains(row)) return null;
    const chips = row.querySelector(':scope > div.flex-1');
    if (chips && chips.contains(integ)) return null;
    return { integ: integ, form: form, row: row, chips: chips };
  }

  // The left group, which never scrolls: the row's child holding Integrations.
  function leftSlot(c) {
    let g = c.integ;
    while (g && g.parentElement !== c.row) g = g.parentElement;
    return g && g !== c.chips ? { parent: g, after: null, left: true } : null;
  }

  // {parent, after}: insert right after `after` inside `parent`, or at the end
  // of `parent` when `after` is null. null when no known anchor is on screen.
  function findSlot() {
    const c = composerRow();
    if (!c) return null;
    if (state.narrowAt && window.innerWidth <= state.narrowAt) return leftSlot(c);
    const imgs = c.form.querySelectorAll('img[alt]');
    for (let i = 0; i < imgs.length; i++) {
      if (imgs[i].getAttribute('alt') !== CFG.thinkingChipLabel) continue;
      const chip = imgs[i].closest('button');
      const wrap = chip ? chip.parentElement : null;
      if (wrap && wrap.parentElement && c.form.contains(wrap.parentElement)) {
        return { parent: wrap.parentElement, after: wrap };
      }
    }
    // The chip is only rendered while the filter is on. Fall back to the end
    // of the chip group the composer always renders next to it.
    const groups = c.chips ? c.chips.querySelectorAll(':scope > div.shrink-0') : [];
    if (groups.length) return { parent: groups[groups.length - 1], after: null };
    return null;
  }

  // Placed in the chip row but cut off by its scroll box: from now on, up to
  // this width, the left group.
  function checkFits(btn) {
    const c = composerRow();
    if (!c || !c.chips || typeof btn.getBoundingClientRect !== 'function') return;
    let a = btn.parentElement;
    while (a && a !== c.chips) a = a.parentElement;
    if (!a) return;
    const r = btn.getBoundingClientRect();
    const box = c.chips.getBoundingClientRect();
    if (r.width === 0) return;
    if (r.left < box.left - 0.5 || r.right > box.right + 0.5) {
      state.narrowAt = window.innerWidth;
      // Now, not on the next ensure(): a clipped button must not stay on
      // screen for a debounce.
      const s = leftSlot(c);
      if (s) s.parent.appendChild(btn);
      return;
    }
    watchChips(c.chips, btn);
  }

  // The chip row can get narrower without a childList change (the model's
  // name fills in, a font loads): check again whenever its size changes.
  function watchChips(chips, btn) {
    if (typeof ResizeObserver !== 'function') return;
    if (!state.resizeObserver) {
      state.resizeObserver = new ResizeObserver(function () {
        const b = document.getElementById(BTN_ID);
        if (b) checkFits(b);
      });
    }
    if (state.watched === chips) return;
    state.resizeObserver.disconnect();
    state.resizeObserver.observe(chips);
    state.resizeObserver.observe(btn);
    state.watched = chips;
  }

  // Wider than where the button stopped fitting: try the chip row again.
  // Narrower: ensure() checks the fit. Moves a width change causes are not
  // the composer fighting the button, so they don't count toward LOOP_LIMIT.
  function onResize() {
    if (state.narrowAt && window.innerWidth > state.narrowAt) {
      state.narrowAt = 0;
      state.inserts = [];
    }
    schedule();
  }

  function removeAll() {
    const all = document.querySelectorAll('#' + BTN_ID);
    for (let i = 0; i < all.length; i++) all[i].remove();
  }

  function ensure() {
    if (state.opening && !state.opening.valid()) state.opening.close();
    if (state.dead) return;
    state.lastPath = location.pathname;
    const chatId = currentChatId();
    let show = false;
    if (chatId) {
      const c = state.cache[chatId];
      if (!c || (!c.ok && Date.now() - c.at > NEGATIVE_TTL_MS)) classify(chatId);
      show = !!(c && c.ok);
    }
    const slot = show ? findSlot() : null;
    if (!slot) {
      removeAll();
      return;
    }
    const all = document.querySelectorAll('#' + BTN_ID);
    let btn = all.length ? all[0] : null;
    for (let i = 1; i < all.length; i++) all[i].remove();
    if (btn && btn.dataset.openclawVersion !== CFG.version) {
      btn.remove();
      btn = null;
    }
    const placed = btn && (slot.after
      ? slot.after.nextElementSibling === btn
      : slot.parent.lastElementChild === btn);
    if (placed) {
      checkFits(btn);
      return;
    }
    const now = Date.now();
    state.inserts = state.inserts.filter(function (t) { return now - t < LOOP_WINDOW_MS; });
    state.inserts.push(now);
    if (state.inserts.length > LOOP_LIMIT) {
      warnOnce('the composer keeps removing the button; giving up until reload', null);
      teardown();
      state.dead = true;
      return;
    }
    if (!btn) btn = makeButton();
    if (slot.after) slot.after.insertAdjacentElement('afterend', btn);
    else slot.parent.appendChild(btn);
    checkFits(btn);
  }

  // The placed button is not on screen: its pane was hidden after the check for the new
  // path ran (the URL can change before the pane flips), so the button has to move.
  function buttonHidden() {
    const all = document.querySelectorAll('#' + BTN_ID);
    const b = all.length ? all[0] : null;
    return !!(b && typeof b.checkVisibility === 'function' && !b.checkVisibility());
  }

  function schedule() {
    if (state.timer || state.dead) return;
    state.timer = setTimeout(function () {
      state.timer = null;
      try { ensure(); } catch (e) { warnOnce('ensure failed', e); }
    }, 150);
  }

  function teardown() {
    if (state.opening) state.opening.close();
    if (state.observer) state.observer.disconnect();
    state.observer = null;
    if (state.timer) clearTimeout(state.timer);
    state.timer = null;
    if (state.poll) clearInterval(state.poll);
    state.poll = null;
    window.removeEventListener('popstate', schedule);
    window.removeEventListener('resize', onResize);
    if (state.resizeObserver) state.resizeObserver.disconnect();
    state.resizeObserver = null;
    state.watched = null;
    document.removeEventListener('click', onToolbarClick, true);
    try { removeAll(); } catch (e) { /* page is going away */ }
  }

  try {
    window.__openclawPageId = state.pageId;
    window[KEY] = {
      version: CFG.version,
      configure: configure,
      teardown: teardown,
      ensure: ensure,
      // For live checks from the console; not used by the page.
      debug: function () {
        const chatId = currentChatId();
        return {
          version: CFG.version, chatId: chatId, prefixes: state.prefixes.slice(),
          cached: chatId ? state.cache[chatId] || null : null, dead: state.dead,
          slot: !!findSlot(), narrowAt: state.narrowAt, buttons: document.querySelectorAll('#' + BTN_ID).length,
          inserts: state.inserts.length,
        };
      },
      actionBody: actionBody,
      openStatus: openStatus,
      opening: () => state.opening,
    };
    state.observer = new MutationObserver(schedule);
    state.observer.observe(document.body, { childList: true, subtree: true });
    window.addEventListener('popstate', schedule);
    state.poll = setInterval(function () {
      if (location.pathname !== state.lastPath || buttonHidden()) schedule();
    }, PATH_POLL_MS);
    if (state.poll && state.poll.unref) state.poll.unref();
    window.addEventListener('resize', onResize);
    document.addEventListener('click', onToolbarClick, true);
    configure(CFG);
  } catch (e) {
    warnOnce('install failed', e);
  }
})();
"""


def _composer_own_function_id():
    """Function id from the module name `function_<id>_<32 hex>`, or None."""
    m = re.match(r"^function_(.+)_[0-9a-f]{32}$", globals().get("__name__") or "")
    return m.group(1) if m else None


def _composer_model_prefixes(model_id=None, own_id=None) -> list:
    """Model-id prefixes that count as OpenClaw chats."""
    prefixes = [_COMPOSER_DEFAULT_MODEL_PREFIX]
    extra = []
    if isinstance(own_id, str) and own_id:
        extra.append(own_id + ".")
    if isinstance(model_id, str) and "." in model_id:
        extra.append(model_id.split(".", 1)[0] + ".")
    for p in extra:
        if p not in prefixes:
            prefixes.append(p)
    return prefixes


CHAT_INFO_MODE = "chat-info"   # the Action's light lookup for the composer script (ELI-628)
_CHAT_INFO_WALK = 500   # a parent loop in a damaged history ends the walk
_CHAT_INFO_USER_ROLE = "user"


def _composer_chat_info(chat) -> dict:
    """What the composer script needs of a chat, without it downloading the chat: its model ids (the chat's own, then the
    current message's) and the message the Status dialog targets, the latest user message on the current branch, else the
    leaf (the walk the page script used to make over the whole chat)."""
    c = chat if isinstance(chat, dict) else {}
    history = c.get("history") if isinstance(c.get("history"), dict) else {}
    messages = history.get("messages") if isinstance(history.get("messages"), dict) else {}
    leaf = history.get("currentId")
    models = [m for m in (c.get("models") if isinstance(c.get("models"), list) else []) if isinstance(m, str)]
    current = messages.get(leaf) if leaf else None
    if isinstance(current, dict) and isinstance(current.get("model"), str) and current["model"]:
        models.append(current["model"])
    target, cursor = leaf, leaf
    for _ in range(_CHAT_INFO_WALK):
        message = messages.get(cursor) if cursor else None
        if not isinstance(message, dict):
            break
        if message.get("role") == _CHAT_INFO_USER_ROLE:
            target = cursor
            break
        cursor = message.get("parentId")
    return {"status": "ok", "models": models, "messageId": target or None}


def _render_composer_button_js(*, session_id=None, model_prefixes=None, chat_id=None,
                               chat_model=None, dispatch_model=None) -> str:
    """The snippet with its config as one JSON literal, `<` escaped so it
    cannot close a script tag. `chat_model` is sent only with `chat_id`."""
    config = {
        "version": _COMPOSER_BUTTON_VERSION,
        "actionId": _COMPOSER_ACTION_ID,
        "modelPrefixes": list(model_prefixes or [_COMPOSER_DEFAULT_MODEL_PREFIX]),
        "sessionId": session_id if isinstance(session_id, str) and session_id else None,
        "chatId": chat_id if isinstance(chat_id, str) and chat_id else None,
        "chatModel": chat_model if chat_id and isinstance(chat_model, str) and chat_model else None,
        "dispatchModel": dispatch_model if isinstance(dispatch_model, str) and dispatch_model else None,
        "statusCopy": {k: UI_TEXT["status_" + k] for k in ("changed", "reload", "slow", "no_message")},
        "thinkingChipLabel": _COMPOSER_THINKING_CHIP_LABEL,
    }
    payload = json.dumps(config).replace("<", "\\u003c")
    return _COMPOSER_BUTTON_JS_TEMPLATE.replace("__OPENCLAW_COMPOSER_CONFIG__", payload)


async def _emit_composer_button(__event_emitter__, *, session_id=None, model_id=None,
                                chat_id=None, model_prefixes=None, chat_model=None) -> bool:
    """Emit the snippet; returns False rather than raise, so it never fails a turn."""
    if not __event_emitter__:
        return False
    try:
        code = _render_composer_button_js(
            session_id=session_id,
            model_prefixes=model_prefixes or _composer_model_prefixes(model_id),
            chat_id=chat_id,
            chat_model=chat_model,
            dispatch_model=chat_model or model_id,
        )
        await __event_emitter__({"type": "execute", "data": {"code": code}})
        return True
    except Exception as ex:
        pipe_log(f"[composer] could not emit the status button: {ex}")
        return False
