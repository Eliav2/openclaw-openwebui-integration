# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built openclaw_status_action.py directly.
# Source of truth: src/openclaw_pipe_pkg/action.py + build.py
# ------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Gateway connection for the Status Action.
#   1. Reuse the Pipe's `_GatewayConnection`, stashed on `open_webui.socket.main`
#      (see `_STALE_CONN_ATTR` in gateway.py). Only ever READ that slot: writing
#      it would let the Pipe's `_reap_stale_gateway_connection()` tear down a
#      connection it does not own.
#   2. Else open our own, owned by this module only. It reuses the Pipe's
#      persisted device identity, so no second `openclaw devices approve`.
# gateway.py is reused verbatim, without the turn writer.

_action_fallback_connection: "_GatewayConnection | None" = None
_action_fallback_lock = asyncio.Lock()


def _pipe_conn_reusable(pipe_conn) -> bool:
    """The Pipe's connection serves the Action unless it moved endpoint or is
    older than this Action (no cron revision to follow: the Pipe deploys on
    its own, so the two can differ)."""
    return pipe_conn is not None and _cron_token(pipe_conn) is not None and not pipe_conn.endpoint_moved()


def _known_action_connection():
    """The connection `_get_action_connection` would use, up or down, without
    connecting: something to wait on while the Gateway is unreachable."""
    try:
        import open_webui.socket.main as _owui_socket_main
        pipe_conn = getattr(_owui_socket_main, _STALE_CONN_ATTR, None)
        if _pipe_conn_reusable(pipe_conn):
            return pipe_conn
    except Exception:
        pass
    return _action_fallback_connection


async def _get_action_connection(valves_getter):
    """Return (connection, source) where source is "pipe" or "action-own"."""
    try:
        import open_webui.socket.main as _owui_socket_main
        pipe_conn = getattr(_owui_socket_main, _STALE_CONN_ATTR, None)
        # A connection opened for an earlier GATEWAY_URL is not reused.
        if _pipe_conn_reusable(pipe_conn):
            await pipe_conn.ensure_connected()
            return pipe_conn, "pipe"
    except Exception as ex:
        pipe_log(f"[status-action] could not reuse Pipe connection: {ex}")

    global _action_fallback_connection
    conn = _action_fallback_connection
    if conn is not None and not conn.endpoint_moved():
        await conn.ensure_connected()
        return conn, "action-own"
    async with _action_fallback_lock:
        conn = _action_fallback_connection
        if conn is None:
            conn = _GatewayConnection(valves_getter)
            await conn.ensure_connected()
        elif conn.endpoint_moved():
            conn = await _replace_moved_connection(conn, lambda: _GatewayConnection(valves_getter))
        else:
            await conn.ensure_connected()
        _action_fallback_connection = conn
        return conn, "action-own"


# ---------------------------------------------------------------------------
# The dialog runs via the "execute" event in the real OWUI page (not a
# sandboxed iframe) to use OWUI's own Tailwind classes and theme. Safe because
# the code is admin-authored and data goes in only as one JSON blob per section.
#
# Each section has its own skeleton and its own `execute` fill, so a slow call
# holds up only its section. Rate Limits waits on Context's sessions.describe
# (shared Task) for the provider. Shared helpers live on `window.__openclawStatus`
# since each fill is a separate script with no shared scope.
# ---------------------------------------------------------------------------

_MODAL_OPEN_JS_TEMPLATE = r"""
(function() {
  const IDENTITY = __OPENCLAW_IDENTITY__;
  // The Action's events reach every page of the user (Open WebUI emits to the
  // user's room), so a page that did not ask for this dialog ignores it. The
  // composer's page id rides on the open request; the native action button
  // sends none, and then every page shows it (the dialog-id guard on each
  // fill and the Action's one-follow-per-dialog rule bound that).
  if (IDENTITY.pageId && window.__openclawPageId !== IDENTITY.pageId) return;
  const opening = IDENTITY.openId && window.__openclawComposerBtn?.opening?.();
  const pending = opening && opening.accept(IDENTITY);
  if (IDENTITY.openId && !pending) {
    // This page dismissed or replaced the shell. Close only the rejected
    // server dialog, never a duplicate delivery of the current dialog.
    if (IDENTITY.dialogId && IDENTITY.dialogId !== window.__openclawStatus?.identity?.dialogId) {
      askAction({ mode: 'status-closed' }).catch(function() {});
    }
    return;
  }
  const existing = !pending && document.getElementById('openclaw-status-modal-root');
  if (existing) {
    // A dialog replaced by this one is dismissed too: tell the Action, so its
    // follow stops reading for a dialog nobody sees (like closeDialog does).
    const old = window.__openclawStatus;
    if (old?.closeDialog) old.closeDialog();
    else if (old && old.identity && old.identity.dialogId && old.askAction) {
      old.askAction({ mode: 'status-closed' }).catch(function() {});
    }
    existing.remove();
  }

  const isDark = document.documentElement.classList.contains('dark');

  // Used-percent -> color: green while healthy, amber approaching the
  // limit, red once it's mostly consumed. Same thresholds for every bar.
  //
  // Inline hex, not Tailwind utility classes: Tailwind only ships the
  // utility classes it finds referenced somewhere in ITS OWN build's
  // source, so a class this injected code invents (rather than one OWUI's
  // own frontend already uses) can silently have zero CSS behind it --
  // confirmed live: 'bg-rose-500' is never referenced anywhere in
  // open-webui/open-webui's own source, so that utility class was never
  // generated in OWUI's compiled stylesheet, and a bar using it rendered
  // as an invisible 0-color fill even at 86% width. Inline styles have no
  // dependency on the host page's Tailwind content scan at all.
  function barColor(usedPercent) {
    if (usedPercent >= 85) return '#f43f5e';
    if (usedPercent >= 60) return '#f59e0b';
    return '#10b981';
  }

  function makeBar(usedPercent) {
    const track = document.createElement('div');
    track.className = 'h-1.5 w-full rounded-full overflow-hidden';
    track.style.backgroundColor = isDark ? '#1f2937' : '#f3f4f6';
    const fill = document.createElement('div');
    const clamped = Math.max(0, Math.min(100, usedPercent));
    fill.className = 'h-full rounded-full';
    fill.style.backgroundColor = barColor(usedPercent);
    fill.style.width = clamped + '%';
    track.appendChild(fill);
    return track;
  }

  function sectionHeader(text) {
    const h = document.createElement('div');
    h.className = 'font-semibold tracking-wide uppercase '
      + 'text-gray-400 dark:text-gray-500 mb-1.5';
    h.style.fontSize = '10px';  // inline: see the panel's width below
    h.textContent = text;
    return h;
  }

  function errorEl(message) {
    const err = document.createElement('div');
    err.className = 'text-sm';
    err.style.color = isDark ? '#fb7185' : '#e11d48';
    err.textContent = message;
    return err;
  }

  // A section still loading: its title (when given) over a pulse.
  function skeletonSection(id, title) {
    const el = document.createElement('div');
    el.id = id;
    el.className = 'mb-4';
    if (title) el.appendChild(sectionHeader(title));
    // Marks the section as still loading until a fill replaces it.
    const pulse = document.createElement('div');
    pulse.dataset.openclawLoading = '1';
    pulse.innerHTML = '<div class="animate-pulse space-y-2">'
      + '<div class="h-3 w-2/3 bg-gray-200 dark:bg-gray-700 rounded"></div>'
      + '<div class="h-3 w-full bg-gray-200 dark:bg-gray-700 rounded"></div>'
      + '</div>';
    el.appendChild(pulse);
    return el;
  }

  // When the data was fetched (epoch ms), on the browser's clock like the
  // rate-limit resets: the Open WebUI server's timezone is not the reader's
  // (ELI-140).
  function clockTime(ms) {
    return new Date(ms).toLocaleTimeString([], {
      hour: '2-digit', minute: '2-digit', second: '2-digit'
    });
  }

  // "Open in OpenClaw": this session's page in the Control UI, in a new tab
  // (CONTROL_UI_URL valve, ELI-141).
  function controlUiLink(url) {
    const a = document.createElement('a');
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.className = 'text-xs text-blue-600 dark:text-blue-400 hover:underline whitespace-nowrap';
    a.textContent = 'Open in OpenClaw ↗';
    return a;
  }

  function touchFooter(fetchedAt, source) {
    const f = document.getElementById('openclaw-status-footer');
    if (f) f.textContent = 'Updated ' + clockTime(fetchedAt) + ' · via ' + source;
  }

  // Same-origin cookies authenticate 0.14.2+. Never mask one with Bearer null.
  function actionHeaders() {
    const headers = { 'Content-Type': 'application/json' };
    try {
      const token = localStorage.getItem('token');
      if (token) headers.Authorization = 'Bearer ' + token;
    } catch (_) { /* same-origin cookie */ }
    return headers;
  }

  function triggerCompact() {
    fetch('/api/chat/actions/openclaw_status_action', {
      method: 'POST',
      headers: actionHeaders(),
      body: JSON.stringify({
        model: IDENTITY.owuiModel,
        chat_id: IDENTITY.chatId,
        id: IDENTITY.messageId,
        session_id: IDENTITY.sessionId,
        dialogId: IDENTITY.dialogId,
        mode: 'compact',
      }),
    }).catch(function(err) {
      const wrap = document.getElementById('openclaw-status-sections');
      if (!wrap) return;
      wrap.innerHTML = '';
      wrap.appendChild(errorEl('Could not start compact: ' + err));
    });
  }

  // TaskSummary timestamps can arrive as either an ISO string or an epoch-ms
  // integer (schema allows both) -- normalize once here rather than in every
  // caller. Elapsed time is computed client-side from raw ms (not a
  // server-formatted duration) for the same reason resetAtMs already is:
  // avoids clock-skew between whenever the RPC resolved and whenever the
  // user actually reads the row.
  function toMs(v) {
    if (v == null) return null;
    if (typeof v === 'number') return v;
    const parsed = new Date(v).getTime();
    return isNaN(parsed) ? null : parsed;
  }

  function elapsedTime(startedAt, endedAt) {
    const startMs = toMs(startedAt);
    if (startMs == null) return '';
    const endMs = toMs(endedAt) || Date.now();
    const deltaS = Math.max(0, Math.floor((endMs - startMs) / 1000));
    const days = Math.floor(deltaS / 86400);
    const hours = Math.floor((deltaS % 86400) / 3600);
    const minutes = Math.floor((deltaS % 3600) / 60);
    if (days) return days + 'd' + String(hours).padStart(2, '0') + 'h';
    if (hours) return hours + 'h' + String(minutes).padStart(2, '0') + 'm';
    if (minutes) return minutes + 'm';
    return deltaS + 's';
  }

  // Until a scheduled run: "in 2h05m", "now" once it is due.
  function untilTime(atMs) {
    const at = toMs(atMs);
    if (at == null) return '';
    if (at <= Date.now()) return 'now';
    return 'in ' + elapsedTime(Date.now(), at);
  }

  // The dialog's own requests back to this same Action, the way
  // triggerCompact() makes one: same-origin, OWUI's stored token, and the
  // opening click's identity, so the Action's pushed fills reach this tab.
  //
  // Capped, as a seatbelt: at most ASK_MAX asks per ASK_WINDOW_MS for this
  // dialog; past it the dialog stops asking for good (closing it still tells
  // the Action) and every later ask rejects, so no loop can flood the server.
  const ASK_MAX = 30;
  const ASK_WINDOW_MS = 10000;
  const askTimes = [];
  let askHalted = false;
  function askAction(extra) {
    if (!(extra && extra.mode === 'status-closed')) {
      if (askHalted) return Promise.reject(new Error('status asks halted'));
      const now = Date.now();
      while (askTimes.length && now - askTimes[0] > ASK_WINDOW_MS) askTimes.shift();
      if (askTimes.length >= ASK_MAX) {
        askHalted = true;
        return Promise.reject(new Error('status asks halted'));
      }
      askTimes.push(now);
    }
    return fetch('/api/chat/actions/openclaw_status_action', {
      method: 'POST',
      headers: actionHeaders(),
      body: JSON.stringify(Object.assign({
        model: IDENTITY.owuiModel,
        chat_id: IDENTITY.chatId,
        id: IDENTITY.messageId,
        session_id: IDENTITY.sessionId,
        dialogId: IDENTITY.dialogId,
      }, extra)),
    });
  }

  // A sub-agent's status as a coloured chip (ELI-155): the run statuses of
  // a child session, and the states an in-process agent's card tells.
  const CHIP = {
    queued: ['Queued', '#9ca3af'], running: ['Running', '#3b82f6'], completed: ['Done', '#10b981'],
    failed: ['Failed', '#f43f5e'], cancelled: ['Cancelled', '#f59e0b'], timed_out: ['Timed out', '#f59e0b'],
    ended: ['Ended', '#9ca3af'], launched: ['Background', '#9ca3af'], returned: ['Returned', '#10b981'],
    'cut off': ['Cut off', '#f59e0b'], scheduled: ['Scheduled', '#9ca3af'], skipped: ['Skipped', '#f59e0b'],
  };
  function setChip(chip, status) {
    const c = CHIP[status] || [String(status || 'unknown'), '#9ca3af'];
    chip.textContent = c[0];
    chip.style.color = c[1];
    chip.style.backgroundColor = c[1] + '22';
    return chip;
  }
  function statusChip(status) {
    const chip = document.createElement('span');
    chip.dataset.openclawChip = '1';
    chip.className = 'shrink-0 rounded-full font-semibold whitespace-nowrap';
    chip.style.fontSize = '11px';
    chip.style.padding = '1px 7px';
    return setChip(chip, status);
  }

  // Inline, for the same reason as barColor(): a class OWUI's build never
  // scanned can carry no CSS.
  function oneLine(el) {
    el.style.whiteSpace = 'nowrap';
    el.style.overflow = 'hidden';
    el.style.textOverflow = 'ellipsis';
    el.style.minWidth = '0';
    return el;
  }

  function clampLines(el, lines) {
    el.style.display = '-webkit-box';
    el.style.webkitBoxOrient = 'vertical';
    el.style.webkitLineClamp = String(lines);
    el.style.overflow = 'hidden';
    return el;
  }

  // A text clamped to `lines`, with "Show all". Whether it is open is kept
  // in `state[name]`, so a refill does not close it again.
  function textBlock(name, text, lines, state) {
    const wrap = document.createElement('div');
    wrap.dataset.openclawBlock = name;
    const body = document.createElement('div');
    body.dataset.openclawBlockText = '1';
    body.className = 'text-sm text-gray-700 dark:text-gray-200 whitespace-pre-wrap break-words';
    body.textContent = text;
    clampLines(body, lines);
    wrap.appendChild(body);
    const more = document.createElement('button');
    more.type = 'button';
    more.dataset.openclawMore = name;
    more.className = 'text-xs text-blue-600 dark:text-blue-400 mt-1';
    // Shown whole, the text scrolls in a box of at most 40% of the screen:
    // uncapped, a long task pushed the header, "Show less" and the whole run
    // below the bottom of the drawer, with nothing to scroll (ELI-201).
    function show(open) {
      body.style.webkitLineClamp = open ? 'unset' : String(lines);
      body.style.maxHeight = open ? '40vh' : '';
      body.style.overflowY = open ? 'auto' : 'hidden';
      body.style.overscrollBehavior = open ? 'contain' : '';
      more.textContent = open ? 'Show less' : 'Show all';
    }
    more.onclick = function() {
      state[name] = !state[name];
      show(state[name]);
      if (state[name]) return;
      // Clamped again, the preview is the text's first lines: a box left
      // scrolled showed two lines from wherever it was (ELI-236). And if
      // whatever holds the block scrolled past its top, bring it back.
      body.scrollTop = 0;
      wrap.scrollIntoView({ block: 'nearest' });
    };
    show(!!state[name]);
    wrap.appendChild(more);
    return wrap;
  }

  // The sub-agent drawer: a compact header, then the run as a read-only chat,
  // as the Pipe's history renderer draws it for the chat.

  // Open WebUI's tool card (ToolCallDisplay.svelte): its markup, classes and
  // icons, so a card here looks like one in the chat.
  const ICON = {
    done: '<svg class="size-4" fill="none" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor" aria-hidden="true">'
      + '<path stroke-linecap="round" stroke-linejoin="round" d="M9 12.75 11.25 15 15 9.75M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z"/></svg>',
    none: '<svg class="size-3.5" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
      + '<path fill-rule="evenodd" d="M12 6.75a5.25 5.25 0 0 1 6.775-5.025.75.75 0 0 1 .313 1.248l-3.32 3.319c.063.475.276.934.641 1.299.365.365.824.578 1.3.64l3.318-3.319a.75.75 0 0 1 1.248.313 5.25 5.25 0 0 1-5.472 6.756c-1.018-.086-1.87.1-2.309.634L7.344 21.3A3.298 3.298 0 1 1 2.7 16.657l8.684-7.151c.533-.44.72-1.291.634-2.309A5.342 5.342 0 0 1 12 6.75ZM4.117 19.125a.75.75 0 0 1 .75-.75h.008a.75.75 0 0 1 .75.75v.008a.75.75 0 0 1-.75.75h-.008a.75.75 0 0 1-.75-.75v-.008Z" clip-rule="evenodd"/></svg>',
    down: '<svg class="size-3" fill="none" viewBox="0 0 24 24" stroke-width="3.5" stroke="currentColor" aria-hidden="true">'
      + '<path stroke-linecap="round" stroke-linejoin="round" d="m19.5 8.25-7.5 7.5-7.5-7.5"/></svg>',
    up: '<svg class="size-3" fill="none" viewBox="0 0 24 24" stroke-width="3.5" stroke="currentColor" aria-hidden="true">'
      + '<path stroke-linecap="round" stroke-linejoin="round" d="m4.5 15.75 7.5-7.5 7.5 7.5"/></svg>',
  };

  function parseJson(text) {
    let value = text;
    while (typeof value === 'string') {
      try { value = JSON.parse(value); } catch (e) { break; }
    }
    return value;
  }

  function cardLabel(text) {
    const el = document.createElement('div');
    el.className = 'text-[0.625rem] uppercase tracking-wider font-normal text-gray-400 dark:text-gray-500 mb-1.5 px-1';
    el.textContent = text;
    return el;
  }

  function cardPre(text, json) {
    const pre = document.createElement('pre');
    pre.className = json
      ? 'text-xs text-gray-600 dark:text-gray-300 whitespace-pre font-mono bg-gray-50 dark:bg-gray-900 rounded-lg p-2 overflow-x-auto'
      : 'text-xs text-gray-600 dark:text-gray-300 whitespace-pre-wrap break-words font-mono';
    pre.textContent = text;
    return pre;
  }

  // One tool call: collapsed, its name and a done mark; open, its input and
  // output. `opened[id]` keeps it open across refills, keyed by the call.
  function toolCard(c, opened) {
    const card = document.createElement('div');
    card.dataset.openclawCard = c.id || '';
    const btn = document.createElement('div');
    btn.dataset.openclawCardButton = '1';
    btn.setAttribute('role', 'button');
    btn.className = 'py-1 text-[0.9375rem] text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 transition '
      + 'w-full min-w-0 cursor-pointer';
    const row = document.createElement('div');
    row.className = 'w-full min-w-0 max-w-full font-normal flex items-center gap-1.5';
    const mark = document.createElement('div');
    mark.className = c.result == null ? 'text-gray-400 dark:text-gray-500' : 'text-emerald-500 dark:text-emerald-400';
    mark.innerHTML = c.result == null ? ICON.none : ICON.done;
    row.appendChild(mark);
    const label = document.createElement('div');
    label.className = 'flex-1 min-w-0 line-clamp-1';
    const name = document.createElement('span');
    name.dataset.openclawCardName = '1';
    name.className = 'text-black dark:text-white';
    name.textContent = c.name;
    label.appendChild(name);
    row.appendChild(label);
    const chevron = document.createElement('div');
    chevron.className = 'flex shrink-0 self-center translate-y-[1px]';
    row.appendChild(chevron);
    btn.appendChild(row);
    card.appendChild(btn);

    const body = document.createElement('div');
    body.className = 'border border-gray-50 dark:border-gray-850 rounded-2xl my-1.5 p-2.5 space-y-2';
    const input = document.createElement('div');
    input.appendChild(cardLabel('Input'));
    const args = parseJson(c.args || '');
    if (args && typeof args === 'object' && !Array.isArray(args)) {
      const list = document.createElement('div');
      list.className = 'px-1 space-y-0.5';
      Object.keys(args).forEach(function(key) {
        const line = document.createElement('div');
        line.className = 'flex gap-2 text-xs py-0.5';
        const k = document.createElement('span');
        k.className = 'font-normal text-gray-600 dark:text-gray-400 shrink-0';
        k.textContent = key;
        const v = document.createElement('span');
        v.className = 'text-gray-800 dark:text-gray-200 break-all';
        v.textContent = typeof args[key] === 'object' ? JSON.stringify(args[key]) : String(args[key]);
        line.appendChild(k);
        line.appendChild(v);
        list.appendChild(line);
      });
      input.appendChild(list);
    } else if (c.args) {
      input.appendChild(cardPre(String(c.args), false));
    }
    body.appendChild(input);
    const output = document.createElement('div');
    output.dataset.openclawCardOutput = '1';
    output.appendChild(cardLabel('Output'));
    if (c.result == null) {
      const none = document.createElement('div');
      none.className = 'text-xs text-gray-400 dark:text-gray-500 px-1';
      none.textContent = 'No result.';
      output.appendChild(none);
    } else {
      const parsed = parseJson(c.result);
      output.appendChild(parsed !== null && typeof parsed === 'object'
        ? cardPre(JSON.stringify(parsed, null, 2), true) : cardPre(c.result, false));
    }
    body.appendChild(output);
    card.appendChild(body);

    function show(open) {
      body.style.display = open ? 'block' : 'none';
      chevron.innerHTML = open ? ICON.up : ICON.down;
      card.dataset.open = open ? 'true' : 'false';
    }
    btn.onclick = function() { opened[c.id] = !opened[c.id]; show(opened[c.id]); };
    show(!!opened[c.id]);
    return card;
  }

  // A message's text, with a safe subset of Markdown: paragraphs, lists,
  // code blocks, **bold**, `code` and http(s) links. Built with textContent,
  // so nothing in the text is ever HTML.
  function inline(parent, text) {
    text.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\(https?:\/\/[^)\s]+\))/).forEach(function(part) {
      if (!part) return;
      let el;
      if (/^\*\*[^*]+\*\*$/.test(part)) {
        el = document.createElement('strong');
        el.textContent = part.slice(2, -2);
      } else if (/^`[^`]+`$/.test(part)) {
        el = document.createElement('code');
        el.className = 'rounded px-1.5 bg-gray-100 dark:bg-gray-800 font-mono text-xs';
        el.textContent = part.slice(1, -1);
      } else if (/^\[[^\]]+\]\(https?:\/\//.test(part)) {
        el = document.createElement('a');
        el.textContent = part.slice(1, part.indexOf(']('));
        el.href = part.slice(part.indexOf('](') + 2, -1);
        el.target = '_blank';
        el.rel = 'noopener noreferrer';
        el.className = 'text-blue-600 dark:text-blue-400 underline';
      } else {
        el = document.createTextNode(part);
      }
      parent.appendChild(el);
    });
  }

  function prose(text) {
    const wrap = document.createElement('div');
    wrap.dataset.openclawText = '1';
    wrap.className = 'text-gray-800 dark:text-gray-200 break-words mb-2';
    wrap.style.fontSize = '15px';
    wrap.style.lineHeight = '1.6';
    String(text).split(/(```[\s\S]*?(?:```|$))/).forEach(function(chunk) {
      if (!chunk.trim()) return;
      if (chunk.indexOf('```') === 0) {
        const code = chunk.replace(/^```[^\n]*\n?/, '').replace(/```$/, '');
        const pre = cardPre(code.replace(/\n$/, ''), true);
        pre.className += ' mb-2';
        wrap.appendChild(pre);
        return;
      }
      chunk.split(/\n\s*\n/).forEach(function(block) {
        const lines = block.split('\n').filter(function(l) { return l.trim(); });
        if (!lines.length) return;
        const bullets = lines.every(function(l) { return /^\s*[-*] /.test(l); });
        const numbers = lines.every(function(l) { return /^\s*\d+[.)] /.test(l); });
        if (bullets || numbers) {
          const list = document.createElement(bullets ? 'ul' : 'ol');
          list.className = (bullets ? 'list-disc ' : '') + 'mb-2';
          list.style.paddingLeft = '1.25rem';  // inline: Open WebUI 0.14.0 ships no pl-5
          if (numbers) list.style.listStyleType = 'decimal';
          lines.forEach(function(l) {
            const li = document.createElement('li');
            inline(li, l.replace(/^\s*(?:[-*]|\d+[.)]) /, ''));
            list.appendChild(li);
          });
          wrap.appendChild(list);
          return;
        }
        const p = document.createElement('p');
        p.className = 'mb-2 whitespace-pre-wrap';
        if (/^#{1,6} /.test(lines[0])) {
          p.className += ' font-semibold';
          lines[0] = lines[0].replace(/^#{1,6} /, '');
        }
        inline(p, lines.join('\n'));
        wrap.appendChild(p);
      });
    });
    return wrap;
  }

  // A turn someone sent the sub-agent after its task, as a chat shows a
  // user message: a bubble on the right.
  function userTurn(text) {
    const row = document.createElement('div');
    row.dataset.openclawUser = '1';
    row.className = 'flex justify-end mb-3';
    const bubble = document.createElement('div');
    bubble.className = 'rounded-3xl bg-gray-50 dark:bg-gray-850 px-4 py-2 text-gray-800 dark:text-gray-200 '
      + 'whitespace-pre-wrap break-words';
    bubble.style.maxWidth = '85%';
    bubble.style.fontSize = '15px';
    bubble.textContent = text;
    row.appendChild(bubble);
    return row;
  }

  function note(kind, text, sub) {
    const el = document.createElement('div');
    el.dataset.openclawNote = kind;
    el.className = 'text-sm text-gray-500 dark:text-gray-400 mt-2 mb-2';
    const line = document.createElement('div');
    line.className = 'flex items-center gap-2';
    if (kind === 'working') {
      const dot = document.createElement('span');
      dot.className = 'inline-block rounded-full bg-blue-500 animate-pulse shrink-0';
      dot.style.width = '8px';
      dot.style.height = '8px';
      line.appendChild(dot);
    }
    const t = document.createElement('span');
    t.textContent = text;
    line.appendChild(t);
    el.appendChild(line);
    if (sub) {
      const s = document.createElement('div');
      s.dataset.openclawLatest = '1';
      s.className = 'text-xs text-gray-400 dark:text-gray-500 mt-1 whitespace-pre-wrap break-words';
      s.textContent = sub;
      clampLines(s, 3);
      el.appendChild(s);
    }
    return el;
  }

  // The header from what is known: the row at open, then each refill.
  function paintDrawer(root, task) {
    if (task.status) {
      const chip = document.getElementById('openclaw-drawer-chip');
      if (chip) setChip(chip, task.status);
      root.dataset.live = (task.status === 'running' || task.status === 'queued') ? 'true' : 'false';
    }
    const time = document.getElementById('openclaw-drawer-time');
    if (time) time.textContent = elapsedTime(task.startedAt, task.endedAt);
    if (task.task) root.__texts.task = task.task;
    if (task.model) root.__texts.model = task.model;
    const head = document.getElementById('openclaw-drawer-task');
    if (head && root.__texts.task && root.dataset.kind !== 'agent') {
      head.innerHTML = '';
      head.appendChild(textBlock('task', root.__texts.task, 2, root.__open));
      // "Show all" only where the clamp hid something (laid out by now).
      const body = head.children[0].children[0], more = head.children[0].children[1];
      if (!root.__open.task && body.scrollHeight <= body.clientHeight) more.style.display = 'none';
    }
    const meta = document.getElementById('openclaw-drawer-meta');
    if (meta) {
      meta.innerHTML = '';
      // Model and parent shrink to an ellipsis; the Control UI link beside
      // them keeps its width, so a long parent name on a phone cannot
      // clip it off the line.
      const info = oneLine(document.createElement('span'));
      info.dataset.openclawMetaInfo = '1';
      info.style.flex = '0 1 auto';
      meta.appendChild(info);
      if (root.__texts.model) info.appendChild(document.createTextNode(root.__texts.model));
      const parent = root.__parent;
      if (parent && parent.title) {
        info.appendChild(document.createTextNode((root.__texts.model ? ' · ' : '') + 'from '));
        let link;
        if (parent.chatId) {
          link = document.createElement('a');
          link.href = '/c/' + parent.chatId;
        } else {
          link = document.createElement('button');
          link.type = 'button';
          link.onclick = function() {
            openSubagentDrawer({ id: parent.childKey, childSessionKey: parent.childKey, title: parent.title });
          };
        }
        link.dataset.openclawParent = '1';
        link.className = 'underline';
        link.textContent = parent.title;
        info.appendChild(link);
      }
      if (root.__controlUiUrl) {
        const link = controlUiLink(root.__controlUiUrl);
        link.style.marginLeft = '8px';
        link.style.flexShrink = '0';
        meta.appendChild(link);
      }
    }
  }

  // The run: every item, then where it stands. Keeps the reader's place: at
  // the bottom it follows the run, scrolled up it stays put.
  function fillDrawer(DATA) {
    const root = document.getElementById('openclaw-drawer-root');
    const stream = document.getElementById('openclaw-drawer-stream');
    if (!root || !stream || root.dataset.taskId !== DATA.childSessionKey) return;
    if (DATA.parent) root.__parent = DATA.parent;
    if (DATA.task) paintDrawer(root, DATA.task);
    const scroller = stream.parentElement;
    const first = !root.__filled;
    const atBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 40;
    const top = scroller.scrollTop;
    root.__filled = true;

    stream.innerHTML = '';
    if (DATA.error) {
      stream.appendChild(errorEl(DATA.error));
      return;
    }
    const earlier = DATA.earlier;
    if (earlier) {
      const box = document.createElement('div');
      box.dataset.openclawEarlier = '1';
      box.className = 'text-xs text-gray-400 dark:text-gray-500 mb-3';
      const t = document.createElement('span');
      t.textContent = earlier.count
        ? earlier.count + ' earlier step' + (earlier.count === 1 ? '' : 's') + ' not shown' + (earlier.more ? ', and more' : '')
        : 'Earlier steps not shown';
      box.appendChild(t);
      if (!root.__earlier) {
        const more = document.createElement('button');
        more.type = 'button';
        more.dataset.openclawShowEarlier = '1';
        more.className = 'text-blue-600 dark:text-blue-400';
        more.style.marginLeft = '0.5rem';  // inline: Open WebUI 0.14.0 ships no ml-2
        more.textContent = 'Show earlier steps';
        more.onclick = function() {
          root.__earlier = true;
          if (root.__ask) root.__ask();
        };
        box.appendChild(more);
      }
      stream.appendChild(box);
    }
    const items = DATA.items || [];
    items.forEach(function(it) {
      if (it.kind === 'user') stream.appendChild(userTurn(it.text));
      else if (it.kind === 'text') stream.appendChild(prose(it.text));
      else if (it.kind === 'tool') stream.appendChild(toolCard(it, root.__cards));
    });
    const status = DATA.task && DATA.task.status;
    if (DATA.task && DATA.task.error) {
      const err = errorEl(DATA.task.error);
      err.dataset.openclawRunError = '1';
      stream.appendChild(err);
    }
    if (DATA.note === 'cli-running') {
      stream.appendChild(note('working', 'Working… tool calls appear when this run ends', DATA.latest));
    } else if (DATA.note === 'cli-stopped') {
      stream.appendChild(note('stopped', 'Stopped: its tool calls were not saved.'
        + ' A claude-cli run saves them when it ends.'));
    } else if (status === 'running' || status === 'queued') {
      const steps = items.filter(function(it) { return it.kind === 'tool'; }).length;
      stream.appendChild(note('working', 'Working… (step ' + (steps + 1) + ')'));
    } else if (DATA.noteText) {
      stream.appendChild(note(DATA.note, DATA.noteText));
    }
    if (!stream.children.length) {
      const empty = document.createElement('div');
      empty.className = 'text-gray-400 dark:text-gray-500 text-xs';
      empty.textContent = 'No messages.';
      stream.appendChild(empty);
    }
    scroller.scrollTop = (first || atBottom) ? scroller.scrollHeight : top;
    const footer = document.getElementById('openclaw-drawer-footer');
    if (footer && DATA.fetchedAt) footer.textContent = 'Updated ' + clockTime(DATA.fetchedAt) + ' · via ' + DATA.source;
  }

  // A full-screen sheet with a ‹ Back button on a phone, a side panel on a
  // wide screen. `task.kind` "child" is a Gateway child session: it fills
  // from the Action, and while it runs the drawer asks again every few
  // seconds until it ends or the drawer closes. "agent" is an in-process
  // Agent call: its task and result, from its card, nothing to fetch.
  function openDrawer(task) {
    const old = document.getElementById('openclaw-drawer-root');
    if (old) (old.__close || function() { old.remove(); })();
    const child = task.kind !== 'agent';
    const phone = (window.innerWidth || 1024) < 768;

    const root = document.createElement('div');
    root.id = 'openclaw-drawer-root';
    root.className = 'fixed inset-0';
    // Inline: Open WebUI's CSS has no `z-[10000]` rule, so with the class the
    // drawer had no z-index at all and opened behind the Status dialog
    // (z-[9999]), which then swallowed every click on it (ELI-118).
    root.style.zIndex = '10000';
    root.dataset.taskId = task.childSessionKey || task.id;
    root.dataset.kind = child ? 'child' : 'agent';
    root.__texts = {};
    root.__open = {};
    root.__cards = {};
    root.__controlUiUrl = task.controlUiUrl || null;
    const onKey = function(e) { if (e.key === 'Escape') close(); };
    function close() {
      if (root.__poll) clearInterval(root.__poll);
      root.__poll = null;
      root.remove();
      document.removeEventListener('keydown', onKey);
    }
    root.__close = close;
    root.__statusOwner = IDENTITY;

    const backdrop = document.createElement('div');
    backdrop.className = 'absolute inset-0';
    backdrop.style.background = 'rgba(0,0,0,0.25)';
    backdrop.onclick = close;
    root.appendChild(backdrop);

    const panel = document.createElement('div');
    panel.className = 'absolute right-0 top-0 bottom-0 '
      + 'bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100 flex flex-col';
    if (phone) {
      panel.style.width = '100%';
      panel.style.left = '0';
    } else {
      // A wide viewport keeps the sub-agent list glanceable beside it.
      panel.className += ' shadow-xl border-l border-gray-100 dark:border-gray-800';
      panel.style.width = 'min(480px, 92vw)';
    }
    panel.addEventListener('click', function(e) { e.stopPropagation(); });
    root.appendChild(panel);

    // The header: name, status and time; model and where it came from; the
    // head of its task.
    const header = document.createElement('div');
    header.className = 'px-4 pt-3 pb-3 border-b border-gray-100 dark:border-gray-800';
    const top = document.createElement('div');
    top.className = 'flex items-center gap-2';
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.onclick = close;
    if (phone) {
      closeBtn.textContent = '‹ Back';
      closeBtn.className = 'text-sm text-blue-600 dark:text-blue-400 shrink-0';
      closeBtn.style.paddingRight = '0.25rem';  // inline: Open WebUI 0.14.0 ships no pr-1
      top.appendChild(closeBtn);
    }
    const titleEl = document.createElement('div');
    titleEl.dataset.openclawTitle = '1';
    titleEl.className = 'text-sm font-semibold flex-1';
    titleEl.textContent = task.title || task.id;
    oneLine(titleEl);
    top.appendChild(titleEl);
    const chip = statusChip(task.status);
    chip.id = 'openclaw-drawer-chip';
    top.appendChild(chip);
    const time = document.createElement('span');
    time.id = 'openclaw-drawer-time';
    time.className = 'text-xs text-gray-500 dark:text-gray-400 shrink-0';
    top.appendChild(time);
    if (!phone) {
      closeBtn.textContent = '×';
      closeBtn.className = 'text-xl leading-none text-gray-400 hover:text-gray-700 '
        + 'dark:hover:text-gray-200 px-1 shrink-0';
      top.appendChild(closeBtn);
    }
    header.appendChild(top);
    const meta = document.createElement('div');
    meta.id = 'openclaw-drawer-meta';
    meta.className = 'text-xs text-gray-500 dark:text-gray-400 mt-1';
    meta.style.display = 'flex';
    meta.style.alignItems = 'baseline';
    meta.style.minWidth = '0';
    header.appendChild(meta);
    const taskHead = document.createElement('div');
    taskHead.id = 'openclaw-drawer-task';
    taskHead.className = 'mt-2';
    header.appendChild(taskHead);
    panel.appendChild(header);

    // The one scroller: the run.
    const content = document.createElement('div');
    content.className = 'flex-1 px-4 py-3';
    content.style.overflowY = 'auto';
    content.style.minHeight = '0';
    const stream = document.createElement('div');
    stream.id = 'openclaw-drawer-stream';
    content.appendChild(stream);
    panel.appendChild(content);
    if (child) stream.appendChild(skeletonSection('openclaw-drawer-loading'));

    if (child) {
      const footer = document.createElement('div');
      footer.id = 'openclaw-drawer-footer';
      footer.className = 'text-[11px] text-gray-400 dark:text-gray-600 px-4 py-2 '
        + 'border-t border-gray-100 dark:border-gray-800';
      footer.textContent = ' ';
      panel.appendChild(footer);
    }

    document.addEventListener('keydown', onKey);
    document.body.appendChild(root);
    paintDrawer(root, task);
    if (!child) {
      // Its task as the turn that started it, its result as the reply.
      const items = [];
      if (task.task) items.push({ kind: 'user', text: task.task });
      if (task.result) items.push({ kind: 'text', text: task.result });
      fillDrawer({ childSessionKey: root.dataset.taskId, items: items,
                   note: task.status === 'running' ? 'working' : 'agent', noteText: {
        launched: 'Running in the background: its report comes as a message of its own.',
        'cut off': 'Cut off: the run ended before it returned.', running: 'Working…' }[task.status] });
      return;
    }

    // Each refresh is one Action request that fills the drawer once; the
    // next waits for it to come back. A fill that ends the run stops it.
    let inflight = false;
    let firstAsk = true;
    function ask() {
      if (inflight) return;
      inflight = true;
      const done = function() { inflight = false; };
      askAction({ mode: 'subagent-detail', opened: true, taskId: root.dataset.taskId,
                  first: firstAsk, earlier: !!root.__earlier }).then(done, done);
      firstAsk = false;
    }
    root.__ask = ask;
    function refresh() {
      if (!root.isConnected || root.dataset.live === 'false') {
        if (root.__poll) clearInterval(root.__poll);
        root.__poll = null;
        return;
      }
      ask();
    }
    if (task.server) firstAsk = false;
    else ask();
    if (root.dataset.live === 'true') root.__poll = setInterval(refresh, IDENTITY.subagentPollMs || 2500);
  }

  function openSubagentDrawer(task) {
    openDrawer(Object.assign({}, task, { kind: 'child' }));
  }

  function openAgentDetail(agent) {
    openDrawer({ kind: 'agent', id: agent.id, title: agent.title, status: agent.state,
                 task: agent.task, result: agent.result, startedAt: agent.startedAt });
  }

  // "Subagents (3)", or "(20 of 31)" when the list is capped.
  function countLabel(name, shown, total) {
    return name + ' (' + (total > shown ? shown + ' of ' + total : shown) + ')';
  }

  // A section that folds (ELI-163): its title with its count, and a chevron.
  // It opens when something in it runs at its first fill and is closed
  // otherwise; a tap wins after that, so a refill leaves it as it is.
  // `onOpen`: what to fetch the first time it is open (once per dialog), and
  // again when the section is drawn anew still waiting for it while open: the
  // reader asked already, so a skeleton must not wait for a tap that came
  // (ELI-268).
  const folds = {};
  const foldFetched = {};
  function collapsible(name, label, live, onOpen) {
    if (!(name in folds)) folds[name] = !!live;
    const wrap = document.createElement('div');
    wrap.dataset.openclawFold = name;
    const head = document.createElement('button');
    head.type = 'button';
    head.dataset.openclawFoldHead = name;
    head.className = 'w-full flex items-center gap-2 text-left mb-1.5 '
      + 'text-gray-400 dark:text-gray-500 hover:text-gray-700 dark:hover:text-gray-200';
    // Divs, not spans: a 10 px span in a list is its time cell.
    const text = document.createElement('div');
    text.className = 'flex-1 font-semibold tracking-wide uppercase';
    text.style.fontSize = '10px';  // inline: see sectionHeader()
    text.textContent = label;
    head.appendChild(text);
    const chevron = document.createElement('div');
    chevron.className = 'flex shrink-0';
    head.appendChild(chevron);
    wrap.appendChild(head);
    const body = document.createElement('div');
    body.dataset.openclawFoldBody = name;
    wrap.appendChild(body);
    function show(open, drawn) {
      body.style.display = open ? 'block' : 'none';
      chevron.innerHTML = open ? ICON.up : ICON.down;
      head.setAttribute('aria-expanded', open ? 'true' : 'false');
      wrap.dataset.open = open ? 'true' : 'false';
      if (open && onOpen && (drawn || !foldFetched[name])) {
        foldFetched[name] = true;
        onOpen();
      }
    }
    head.onclick = function() { folds[name] = !folds[name]; show(folds[name]); };
    show(folds[name], true);
    return { wrap: wrap, body: body };
  }

  // A section's error, under its own title, in its own place.
  function sectionError(name, message) {
    const section = document.getElementById('openclaw-status-section-' + name);
    if (!section) return;
    section.innerHTML = '';
    section.className = 'mb-4';
    const title = SECTIONS.find(function(s) { return s[0] === name; });
    if (title) section.appendChild(sectionHeader(title[1]));
    section.appendChild(errorEl(message));
  }

  // The dialog's sections, drawn at open with their titles: each fills on
  // its own (ELI-163), so the dialog never waits for its slowest source.
  const SECTIONS = __OPENCLAW_SECTIONS__;
  function skeletons(wrap) {
    SECTIONS.forEach(function(s) {
      wrap.appendChild(skeletonSection('openclaw-status-section-' + s[0], s[1]));
    });
  }

  // One list row (ELI-155): a one-line title, a status chip and the time,
  // then optional one-line `meta` lines, then at most two lines of preview. A
  // row with `open` is a button that opens its detail.
  function listRow(o) {
    const el = document.createElement(o.open ? 'button' : 'div');
    if (o.open) {
      el.type = 'button';
      el.onclick = o.open;
    }
    el.dataset[o.kind] = '1';
    el.className = 'w-full block text-left py-1.5 px-1.5 -mx-1.5 rounded-lg'
      + (o.open ? ' hover:bg-gray-50 dark:hover:bg-gray-850' : '');
    const top = document.createElement('div');
    top.className = 'flex items-center gap-2';
    const titleEl = document.createElement('div');
    titleEl.dataset.openclawTitle = '1';
    titleEl.className = 'text-sm text-gray-700 dark:text-gray-200 flex-1';
    titleEl.textContent = o.title;
    top.appendChild(oneLine(titleEl));
    top.appendChild(statusChip(o.status));
    if (o.time) top.appendChild(o.time);
    el.appendChild(top);
    (o.meta || []).filter(Boolean).forEach(function(text) {
      // Wraps, never cut: on a phone the owner ("by another chat of yours")
      // would not fit beside the time.
      const meta = document.createElement('div');
      meta.dataset.openclawMeta = '1';
      meta.className = 'text-xs text-gray-500 dark:text-gray-400 mt-0.5 break-words';
      meta.textContent = text;
      el.appendChild(meta);
    });
    if (o.preview) {
      const preview = document.createElement('div');
      preview.dataset.openclawPreview = '1';
      preview.className = 'text-xs text-gray-400 dark:text-gray-500 break-words mt-0.5';
      preview.textContent = o.preview;
      el.appendChild(clampLines(preview, 2));
    }
    return el;
  }

  function timeCell(text) {
    const cell = document.createElement('span');
    cell.className = 'text-gray-400 dark:text-gray-500 shrink-0';
    cell.style.fontSize = '10px';
    cell.textContent = text;
    return cell;
  }

  // A run's time: counting up while it runs (the dialog's ticker rewrites a
  // cell marked with its start), its duration once it ended.
  function elapsedCell(startedAt, endedAt, running) {
    const cell = timeCell(elapsedTime(startedAt, endedAt));
    const startMs = toMs(startedAt);
    if (running && !endedAt && startMs != null) cell.dataset.openclawStartedMs = String(startMs);
    return cell;
  }

  function noteEl(text) {
    const el = document.createElement('div');
    el.className = 'text-xs text-gray-400 dark:text-gray-500 mb-1';
    el.textContent = text;
    return el;
  }

  window.__openclawStatus = {
    identity: IDENTITY, isDark: isDark, barColor: barColor, makeBar: makeBar,
    sectionHeader: sectionHeader, errorEl: errorEl,
    skeletonSection: skeletonSection, touchFooter: touchFooter, clockTime: clockTime, controlUiLink: controlUiLink,
    triggerCompact: triggerCompact, elapsedTime: elapsedTime, untilTime: untilTime, toMs: toMs,
    openSubagentDrawer: openSubagentDrawer, openAgentDetail: openAgentDetail, openDrawer: openDrawer,
    fillDrawer: fillDrawer, statusChip: statusChip, oneLine: oneLine, clampLines: clampLines,
    countLabel: countLabel, collapsible: collapsible, listRow: listRow, timeCell: timeCell,
    elapsedCell: elapsedCell, noteEl: noteEl, sectionError: sectionError, skeletons: skeletons,
    askAction: askAction, closeDialog: closeDialog, current: () => !opening || opening.valid(),
  };

  const root = pending || document.createElement('div');
  root.id = 'openclaw-status-modal-root';
  root.className = 'fixed inset-0 z-[9999] flex items-center justify-center';
  root.style.background = 'rgba(0,0,0,0.4)';

  const panel = document.createElement('div');
  panel.className = 'bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100 '
    + 'rounded-2xl shadow-xl border border-gray-100 dark:border-gray-800 p-5';
  // Inline, not a `w-[380px] max-w-[90vw]` utility class: same reasoning as
  // barColor() below -- an arbitrary-value class OWUI's own Tailwind build
  // never scanned out of its own source can silently carry zero CSS.
  // min() keeps this mobile-first: a narrow viewport wins the 88vw side (a
  // visible margin, not edge-to-edge), a wide one wins the 380px cap.
  panel.style.width = 'min(380px, 88vw)';
  // Up to 20 sub-agents of each kind (ELI-152) outgrow a phone screen: the
  // panel is capped to the screen and its sections scroll between the title
  // bar and the footer, which stay in view (ELI-163).
  panel.style.maxHeight = '88vh';
  panel.style.display = 'flex';
  panel.style.flexDirection = 'column';
  panel.addEventListener('click', function(e) { e.stopPropagation(); });

  // Dismissed: tell the Action, so its open request stops reading for a
  // dialog nobody sees (ELI-163). Best effort; its follow is bounded anyway.
  function closeDialog() {
    if (!root.isConnected) return;
    root.remove();
    const drawer = document.getElementById('openclaw-drawer-root');
    if (drawer?.__statusOwner === IDENTITY) drawer.__close();
    if (window.__openclawStatus?.identity === IDENTITY) window.__openclawStatus = null;
    document.removeEventListener('keydown', onKey);
    if (IDENTITY.dialogId) askAction({ mode: 'status-closed' }).catch(function() {});
  }

  const header = document.createElement('div');
  header.className = 'flex items-center justify-between mb-3';
  header.style.flexShrink = '0';
  const title = document.createElement('div');
  title.className = 'text-sm font-semibold';
  title.textContent = 'Claw';
  header.appendChild(title);
  const headerEnd = document.createElement('div');
  headerEnd.className = 'flex items-center gap-3';
  if (IDENTITY.controlUiUrl) headerEnd.appendChild(controlUiLink(IDENTITY.controlUiUrl));
  header.appendChild(headerEnd);
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.textContent = '×';
  closeBtn.className = 'text-xl leading-none text-gray-400 hover:text-gray-700 '
    + 'dark:hover:text-gray-200 px-1';
  closeBtn.onclick = closeDialog;
  headerEnd.appendChild(closeBtn);
  panel.appendChild(header);

  const sections = document.createElement('div');
  sections.id = 'openclaw-status-sections';
  sections.style.overflowY = 'auto';
  sections.style.minHeight = '0';
  sections.style.flex = '1 1 auto';
  skeletons(sections);
  panel.appendChild(sections);

  const footer = document.createElement('div');
  footer.id = 'openclaw-status-footer';
  footer.className = 'text-[11px] text-gray-400 dark:text-gray-600 pt-3 '
    + 'border-t border-gray-100 dark:border-gray-800';
  footer.textContent = ' ';
  footer.style.flexShrink = '0';
  panel.appendChild(footer);

  root.appendChild(panel);
  root.addEventListener('click', closeDialog);
  const onKey = function(e) {
    if (e.key === 'Escape') closeDialog();
  };
  document.addEventListener('keydown', onKey);

  // A running sub-agent's elapsed time counts up while the dialog is open
  // (ELI-120): the Subagents fill writes it once, so a child spawned a
  // second before the dialog opened kept saying "1s". The fill marks those
  // cells with data-openclaw-started-ms; one ticker per dialog rewrites
  // them every second and stops itself once the dialog is gone. Reopening
  // replaces the previous dialog, so its ticker is cleared first.
  if (window.__openclawStatusTicker) clearInterval(window.__openclawStatusTicker);
  const ticker = setInterval(function() {
    if (!root.isConnected) {
      clearInterval(ticker);
      return;
    }
    root.querySelectorAll('[data-openclaw-started-ms]').forEach(function(el) {
      el.textContent = elapsedTime(Number(el.dataset.openclawStartedMs), null);
    });
    root.querySelectorAll('[data-openclaw-next-ms]').forEach(function(el) {
      el.textContent = untilTime(Number(el.dataset.openclawNextMs));
    });
  }, 1000);
  window.__openclawStatusTicker = ticker;

  if (opening) opening.dismiss = closeDialog;
  if (!pending) document.body.appendChild(root);
})();
"""

# Post-compact refresh only: _MODAL_COMPACTING_JS replaced the sections, so
# recreate their skeletons before the refreshed reads.
_RESET_SECTIONS_JS = r"""
(function() {
  const wrap = document.getElementById('openclaw-status-sections');
  const S = window.__openclawStatus;
  if (!wrap || !S) return;
  // The refresh's reads are a new dialog's: the page's later requests name it.
  S.identity.dialogId = __OPENCLAW_DIALOG_ID__;
  wrap.innerHTML = '';
  S.skeletons(wrap);
})();
"""

# Fired the moment a compact starts: a distinct "Compacting..." state, since
# compaction is an LLM call that can take a while.
_MODAL_COMPACTING_JS = r"""
(function() {
  const wrap = document.getElementById('openclaw-status-sections');
  if (!wrap) return;
  wrap.innerHTML = '';

  const isDark = document.documentElement.classList.contains('dark');

  const box = document.createElement('div');
  box.className = 'flex flex-col items-center justify-center py-6 text-center';

  const spinner = document.createElement('div');
  spinner.className = 'animate-spin rounded-full h-6 w-6 border-2 mb-3';
  spinner.style.borderColor = isDark ? '#4b5563' : '#d1d5db';
  spinner.style.borderTopColor = 'transparent';
  box.appendChild(spinner);

  const title = document.createElement('div');
  title.className = 'text-sm font-medium text-gray-700 dark:text-gray-200';
  title.textContent = 'Compacting…';
  box.appendChild(title);

  const sub = document.createElement('div');
  sub.className = 'text-xs text-gray-400 dark:text-gray-500 mt-1';
  sub.textContent = 'This can take a moment for long conversations.';
  box.appendChild(sub);

  wrap.appendChild(box);
})();
"""

# Dialog-wide error (connection failure, "busy" guard, compact timeout).
_SECTIONS_ERROR_JS_TEMPLATE = r"""
(function() {
  const MESSAGE = __OPENCLAW_ERROR_MESSAGE__;
  const wrap = document.getElementById('openclaw-status-sections');
  if (!wrap) return;
  wrap.innerHTML = '';
  const S = window.__openclawStatus;
  if (S) {
    wrap.appendChild(S.errorEl(MESSAGE));
  } else {
    wrap.textContent = MESSAGE;
  }
})();
"""

_CONTEXT_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const section = document.getElementById('openclaw-status-section-context');
  const S = window.__openclawStatus;
  if (!section || !S) return;
  if (DATA.error) {
    S.sectionError('context', DATA.error);
    return;
  }
  section.innerHTML = '';
  section.className = 'mb-4';

  const sub = document.createElement('div');
  sub.className = 'text-xs text-gray-500 dark:text-gray-400 mb-3';
  sub.textContent = DATA.provider + (DATA.model ? (' · ' + DATA.model) : '');
  section.appendChild(sub);

  // A compaction the Gateway refused, in its own words (ELI-209).
  function addNotice() {
    if (!DATA.notice) return;
    const notice = S.errorEl(DATA.notice);
    notice.className += ' mt-2';
    section.appendChild(notice);
  }

  if (!DATA.context) {
    const empty = document.createElement('div');
    empty.className = 'text-gray-400 dark:text-gray-500 text-xs';
    empty.textContent = 'No context data available for this session yet.';
    section.appendChild(empty);
    addNotice();
    return;
  }

  const headerRow = document.createElement('div');
  headerRow.className = 'flex items-center justify-between mb-1.5';
  const headerLabel = document.createElement('div');
  headerLabel.className = 'font-semibold tracking-wide uppercase '
    + 'text-gray-400 dark:text-gray-500';
  headerLabel.style.fontSize = '10px';
  headerLabel.textContent = 'Context';
  headerRow.appendChild(headerLabel);
  if (S.identity.chatId && S.identity.messageId && S.identity.sessionId) {
    const compactBtn = document.createElement('button');
    compactBtn.type = 'button';
    compactBtn.textContent = 'Compact';
    compactBtn.className = 'font-medium px-2 py-0.5 rounded-full '
      + 'border border-gray-200 dark:border-gray-700 text-gray-500 dark:text-gray-400 '
      + 'hover:text-gray-800 dark:hover:text-gray-100';
    compactBtn.style.fontSize = '10px';
    compactBtn.onclick = S.triggerCompact;
    headerRow.appendChild(compactBtn);
  }
  section.appendChild(headerRow);

  section.appendChild(S.makeBar(DATA.context.pct));
  const label = document.createElement('div');
  label.className = 'text-xs text-gray-500 dark:text-gray-400 mt-1.5';
  label.textContent = DATA.context.usedTokens + ' / ' + DATA.context.totalTokens
    + ' tokens · ' + DATA.context.pct + '%';
  section.appendChild(label);
  addNotice();

  if (DATA.goal) {
    const goalWrap = document.createElement('div');
    goalWrap.className = 'mt-3 pt-3 border-t border-gray-100 dark:border-gray-800';
    goalWrap.appendChild(S.sectionHeader('Goal'));
    const line = document.createElement('div');
    line.className = 'text-sm text-gray-700 dark:text-gray-200';
    line.textContent = DATA.goal.line;
    goalWrap.appendChild(line);
    if (DATA.goal.pct !== null) {
      const barWrap = document.createElement('div');
      barWrap.className = 'mt-1.5';
      barWrap.appendChild(S.makeBar(DATA.goal.pct));
      goalWrap.appendChild(barWrap);
    }
    section.appendChild(goalWrap);
  }

  S.touchFooter(DATA.fetchedAt, DATA.source);
})();
"""

# Always shown for a real provider: usage.status can report zero windows while
# a run is in flight, and a missing section looked like a missing feature.
_LIMITS_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const section = document.getElementById('openclaw-status-section-limits');
  const S = window.__openclawStatus;
  if (!section || !S) return;
  section.innerHTML = '';

  section.className = 'mb-4';
  section.appendChild(S.sectionHeader('Rate limits'));
  if (DATA.error) {
    section.appendChild(S.errorEl(DATA.error));
    return;
  }

  if (!DATA.provider || DATA.provider === '?') {
    section.appendChild(S.noteEl('This session has no provider yet.'));
    return;
  }

  if (DATA.windows.length === 0 && DATA.entry) {
    // The provider answered with a plan but no usage windows (xAI SuperGrok,
    // ELI-327): its own words instead of the generic note.
    const E = DATA.entry;
    const parts = [E.name];
    if (E.plan && E.plan !== E.name) parts.push(E.plan);
    if (E.summary) parts.push(E.summary);
    const head = document.createElement('div');
    head.className = 'text-xs text-gray-600 dark:text-gray-300';
    head.textContent = parts.join(' · ');
    section.appendChild(head);
    E.billing.forEach(function(b) {
      const row = document.createElement('div');
      row.className = 'mt-2 flex items-center justify-between text-xs '
        + 'text-gray-600 dark:text-gray-300';
      const labelEl = document.createElement('span');
      labelEl.textContent = b.label;
      const valueEl = document.createElement('span');
      valueEl.textContent = b.value;
      row.appendChild(labelEl);
      row.appendChild(valueEl);
      section.appendChild(row);
    });
  } else if (DATA.windows.length === 0) {
    const note = document.createElement('div');
    note.className = 'text-xs text-gray-400 dark:text-gray-500';
    note.textContent = 'No rate-limit data available right now'
      + (DATA.sessionActive ? ' (a response is in progress).' : '.');
    section.appendChild(note);
  }
  DATA.windows.forEach(function(w, i) {
    const row = document.createElement('div');
    row.className = i > 0 ? 'mt-3' : '';
    const top = document.createElement('div');
    top.className = 'flex items-center justify-between text-xs '
      + 'text-gray-600 dark:text-gray-300 mb-1';
    const labelEl = document.createElement('span');
    labelEl.textContent = w.label;
    const pctEl = document.createElement('span');
    pctEl.textContent = Math.round(w.usedPercent) + '% used';
    top.appendChild(labelEl);
    top.appendChild(pctEl);
    row.appendChild(top);
    row.appendChild(S.makeBar(w.usedPercent));
    if (w.resetIn) {
      const reset = document.createElement('div');
      reset.className = 'text-[11px] text-gray-400 dark:text-gray-500 mt-1';
      let text = 'resets in ' + w.resetIn;
      if (w.resetAtMs) {
        // Formatted in the browser's own local timezone, not computed
        // server-side -- the gateway/OWUI container's system timezone and
        // the person actually looking at this dialog aren't guaranteed to
        // be the same, so doing this client-side is the only way to get
        // it right regardless of where either runs.
        const abs = new Date(w.resetAtMs).toLocaleTimeString([], {
          hour: '2-digit', minute: '2-digit'
        });
        text += ' · ' + abs;
      }
      reset.textContent = text;
      row.appendChild(reset);
    }
    section.appendChild(row);
  });

  S.touchFooter(DATA.fetchedAt, DATA.source);
})();
"""

# The Subagents section (ELI-152/155/163): a fold opened for the first time
# with rows still `pending` asks the Action for them (mode "subagent-rows").
_SUBAGENTS_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const S = window.__openclawStatus;
  const section = document.getElementById('openclaw-status-section-subagents');
  if (!section || !S) return;
  if (DATA.error) {
    S.sectionError('subagents', DATA.error);
    return;
  }
  section.innerHTML = '';
  section.className = 'mb-4';
  const tasks = DATA.tasks || [];
  const live = tasks.some(function(t) { return t.status === 'running' || t.status === 'queued'; });
  // A failed ask (a dropped phone connection, a proxy's error page) says so
  // in the fold with a Retry; a good one is answered by the Action's fill.
  function loadRows() {
    S.askAction({ mode: 'subagent-rows' }).then(function(r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
    }).catch(function(err) {
      fold.body.innerHTML = '';
      fold.body.appendChild(S.errorEl('Could not load the sub-agents: ' + ((err && err.message) || err)));
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'mt-1 text-xs underline text-gray-500 dark:text-gray-400';
      retry.textContent = 'Retry';
      retry.onclick = function() {
        fold.body.innerHTML = '';
        fold.body.appendChild(S.skeletonSection('openclaw-status-subagents-loading'));
        loadRows();
      };
      fold.body.appendChild(retry);
    });
  }
  const fold = S.collapsible('subagents', S.countLabel('Subagents', tasks.length, DATA.total || 0), live,
    DATA.pending ? loadRows : null);
  section.appendChild(fold.wrap);
  if (!tasks.length) {
    fold.body.appendChild(S.noteEl('No sub-agents in this chat.'));
  } else if (DATA.pending) {
    fold.body.appendChild(S.skeletonSection('openclaw-status-subagents-loading'));
  }
  if (!DATA.pending) tasks.forEach(function(t) {
    const running = t.status === 'running';
    fold.body.appendChild(S.listRow({
      kind: 'openclawRow', title: t.title || t.id, status: t.status,
      time: S.elapsedCell(t.startedAt, t.endedAt, running),
      preview: running ? t.progressSummary : (t.terminalSummary || t.error),
      open: function() { S.openSubagentDrawer(t); },
    }));
  });
  S.touchFooter(DATA.fetchedAt, DATA.source);
})();
"""

# Claude Code's in-process Agent calls (ELI-152, ELI-155): not Gateway
# sessions, read from Open WebUI's copy of the chat alone.
_AGENTS_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const S = window.__openclawStatus;
  const section = document.getElementById('openclaw-status-section-agents');
  if (!section || !S) return;
  if (DATA.error) {
    S.sectionError('agents', DATA.error);
    return;
  }
  section.innerHTML = '';
  section.className = 'mb-4';
  const agents = DATA.agents || [];
  const live = agents.some(function(a) { return a.state === 'running'; });
  const fold = S.collapsible('agents', S.countLabel('In-process agents', agents.length, DATA.total || 0), live);
  section.appendChild(fold.wrap);
  // A long chat is read from its recent messages only (DATA.recent of them).
  const where = DATA.recent ? 'in this chat\'s last ' + DATA.recent + ' messages' : 'in this chat';
  fold.body.appendChild(S.noteEl(agents.length
    ? 'Claude Code Agent calls ' + where + ', as their tool cards show them.'
    : 'No Claude Code Agent calls ' + where + '.'));
  agents.forEach(function(a) {
    // When its reply started, on the reader's clock.
    const started = S.toMs(a.startedAt);
    let when = null;
    if (started != null) {
      when = S.timeCell(new Date(started).toLocaleString([], {
        month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
      }));
      when.title = 'Started';
    }
    fold.body.appendChild(S.listRow({
      kind: 'openclawAgentRow', title: a.title, status: a.state, time: when, preview: a.result,
      open: function() { S.openAgentDetail(a); },
    }));
  });
})();
"""

# The Thinking level section (ELI-442): the user's own default for chats that set none in Advanced Params.
# It is a key in their Open WebUI settings (thinking.py), not a user valve, so Open WebUI draws no Valves
# button of its own in the composer. A change is saved at once by the Action's `thinking-default` mode.
_THINKING_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const S = window.__openclawStatus;
  const section = document.getElementById('openclaw-status-section-thinking');
  if (!section || !S) return;
  if (DATA.error) {
    S.sectionError('thinking', DATA.error);
    return;
  }
  section.innerHTML = '';
  section.className = 'mb-4';
  section.appendChild(S.sectionHeader('Thinking level'));
  const select = document.createElement('select');
  select.id = 'openclaw-thinking-default';
  select.className = 'w-full text-sm rounded-lg bg-gray-50 dark:bg-gray-800 border border-gray-200 '
    + 'dark:border-gray-700 px-2 py-1.5 mb-1';
  // ELI-652: the levels are the ones the Gateway offers for this chat's model, as its ids; DATA.unset sends no
  // level (the model's own). A saved level the model does not offer is kept and shown as such, never converted.
  const modelName = DATA.model || 'this chat\'s model';
  const addOption = function(level, text, disabled) {
    const option = document.createElement('option');
    option.value = level;
    option.textContent = text;
    option.disabled = !!disabled;
    select.appendChild(option);
  };
  (DATA.levels || []).forEach(function(level) {
    addOption(level, level === DATA.unset ? 'Model default (inherit)' : level, false);
  });
  // Only an advertised or empty ladder says what the model does not offer; otherwise it is not known.
  const known = DATA.state === 'advertised' || DATA.state === 'empty';
  if (DATA.unsupported) {
    addOption(DATA.current, DATA.current + (known ? ' (not offered by ' + modelName + ')' : ' (saved, not checked)'), true);
  }
  select.value = DATA.current;
  // What is stored: the level this dialog loaded, then the last one a save went through for. A failed save puts
  // the list back to it, not to the level the dialog opened with.
  let saved = DATA.current;
  const source = {
    advertised: 'The levels are the ones the Gateway offers for ' + modelName + '.',
    empty: 'The Gateway offers no thinking levels for ' + modelName + '.',
    unknown: 'The Gateway lists no thinking levels for ' + modelName + '.',
    unavailable: 'Could not read the thinking levels from the Gateway; only Model default can be saved now.',
  }[DATA.state] || '';
  const kept = !DATA.unsupported ? ''
    : known ? ' Your saved level ' + DATA.current + ' is kept, but ' + modelName + ' does not offer it, so it uses its own level.'
      : ' Your saved level ' + DATA.current + ' is kept; the Gateway decides at send time.';
  const note = S.noteEl('Your default for chats that set no level in Advanced Params (Reasoning Effort). '
    + 'Model default sends no level, so the model uses its own. ' + source + kept);
  select.onchange = function() {
    const level = select.value;
    select.disabled = true;
    note.textContent = 'Saving...';
    return S.askAction({ mode: 'thinking-default', level: level })
      .then(function(r) { return r.json(); })
      .then(function(r) {
        if (!r || r.status !== 'ok') throw new Error((r && r.detail) || 'not saved');
        saved = level;
        note.textContent = 'Saved: ' + (level === DATA.unset ? 'Model default' : level) + '.';
      })
      .catch(function(err) {
        note.textContent = 'Could not save: ' + err.message;
        select.value = saved;
      })
      .then(function() { select.disabled = false; });
  };
  section.appendChild(select);
  section.appendChild(note);
})();
"""

# The Background section (ELI-163): this chat's background work and bound
# automations. A missing or failed source says so in a note.
_BACKGROUND_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const S = window.__openclawStatus;
  const section = document.getElementById('openclaw-status-section-background');
  if (!section || !S) return;
  if (DATA.error) {
    S.sectionError('background', DATA.error);
    return;
  }
  const isLive = function(r) { return r.status === 'running' || r.status === 'queued'; };

  // ELI-256: the Gateway pushes nothing when a background task ends, so
  // while a row runs the open dialog reads the section again, one ask at a
  // time, as the drawer follows its child (ELI-155). The fill each ask
  // brings sets the next; an ask that brought none (failed, or its fill was
  // lost) tries again; none once the dialog is gone. A read that failed
  // keeps following and, on a refill, keeps the rows shown (ELI-261): only a
  // good read with nothing running ends it.
  const failed = (DATA.errors || []).length > 0;
  function follow(rows) {
    clearTimeout(S.bgPoll);
    S.bgFills = (S.bgFills || 0) + 1;
    if (!failed && !rows.some(isLive)) return;
    const wait = S.identity.backgroundPollMs || 5000;
    function ask() {
      if (!section.isConnected) return;
      const fills = S.bgFills;
      const again = function() {
        if (S.bgFills === fills) S.bgPoll = setTimeout(ask, wait);
      };
      S.askAction({ mode: 'background-rows' }).then(again, again);
    }
    S.bgPoll = setTimeout(ask, wait);
  }
  if (failed && DATA.refill && S.bgShown) {
    follow(S.bgShown);
    return;
  }

  section.innerHTML = '';
  section.className = 'mb-4';
  const rows = DATA.rows || [];
  if (!failed) S.bgShown = rows;
  const live = rows.some(isLive);
  const fold = S.collapsible('background', S.countLabel('Background', rows.length, DATA.total || 0), live);
  section.appendChild(fold.wrap);

  // The row's second line: what it is, then what it says. The title keeps
  // the whole first line.
  function line(kind, detail) {
    return [kind, detail].filter(Boolean).join(' · ') || null;
  }
  // An automation: its error when it failed, else when it runs next.
  function automationDetail(r) {
    if (r.status === 'failed') {
      return (r.failedInARow > 1 ? 'failed ' + r.failedInARow + ' times in a row: ' : '') + (r.error || '');
    }
    if (r.status === 'running' || !r.nextRunAtMs) return null;
    return 'next run ' + new Date(r.nextRunAtMs).toLocaleString([], {
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
    });
  }
  function row(r) {
    if (r.job) {
      return S.listRow({ kind: 'openclawBgRow', title: r.title, status: r.status,
                         time: r.status === 'running' ? S.elapsedCell(r.startedAt, null, true) : null,
                         preview: line(r.kind, automationDetail(r)) });
    }
    let el = null;
    el = S.listRow({
      kind: 'openclawBgRow', title: r.title, status: r.status,
      time: S.elapsedCell(r.startedAt, r.endedAt, isLive(r)), preview: line(r.kind, r.preview),
      open: r.agent ? function() { S.openAgentDetail(r.agent); }
        : r.command ? function() { toggleCommand(el, r.command); } : null,
    });
    // ELI-232: the whole command, on hover and on a tap.
    if (r.command) el.title = r.command;
    if (r.command && opened[r.command]) showCommand(el, r.command);
    return el;
  }
  // A command shown stays shown when the section is read again (ELI-256).
  const opened = S.bgCommandsShown = S.bgCommandsShown || {};
  function toggleCommand(el, command) {
    const shown = el.querySelectorAll('[data-openclaw-command]')[0];
    if (shown) {
      shown.remove();
      delete opened[command];
      return;
    }
    opened[command] = true;
    showCommand(el, command);
  }
  function showCommand(el, command) {
    const pre = document.createElement('div');
    pre.dataset.openclawCommand = '1';
    pre.className = 'text-xs font-mono text-gray-500 dark:text-gray-400 whitespace-pre-wrap break-all mt-1 '
      + 'p-1.5 rounded bg-gray-50 dark:bg-gray-850';
    pre.textContent = command;
    el.appendChild(pre);
  }

  (DATA.errors || []).forEach(function(e) { fold.body.appendChild(S.errorEl(e)); });
  if (!DATA.tasksAvailable) {
    fold.body.appendChild(S.noteEl('Background commands and media jobs are not available on this Gateway.'));
  }
  if (!rows.length) fold.body.appendChild(S.noteEl('Nothing in the background for this chat.'));
  rows.forEach(function(r) { fold.body.appendChild(row(r)); });
  S.touchFooter(DATA.fetchedAt, DATA.source);
  follow(rows);
})();
"""

# The Scheduled section: this chat's automations, read-only. Each row: when
# it fires next (counting down) and at what time, once or how often, the
# first line of its message, and who made it. Unreadable says so, never "0".
# After each fill the page asks for the next one; the Action answers when the
# Gateway's `cron` event says the jobs changed (no timer).
_SCHEDULED_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const S = window.__openclawStatus;
  const section = document.getElementById('openclaw-status-section-scheduled');
  if (!section || !S) return;
  section.innerHTML = '';
  section.className = 'mb-4';
  // The rows shown stay; a note under them says they may be old.
  S.schedStale = function(text) {
    const el = document.getElementById('openclaw-status-section-scheduled');
    if (!el) return;
    let note = el.querySelectorAll('[data-openclaw-sched-stale]')[0];
    if (!note) {
      note = S.noteEl(text);
      note.dataset.openclawSchedStale = '1';
      el.appendChild(note);
    }
    note.textContent = text;
  };
  const rows = DATA.rows || [];
  const known = DATA.available && !DATA.error;
  const label = known ? S.countLabel('Scheduled', rows.length, DATA.total || 0) : 'Scheduled';
  const fold = S.collapsible('scheduled', label, rows.some(function(r) { return r.status === 'running'; }));
  section.appendChild(fold.wrap);
  if (DATA.error) fold.body.appendChild(S.errorEl(DATA.error));
  else if (!DATA.available) {
    fold.body.appendChild(S.noteEl('Scheduled automations are unavailable on this Gateway.'));
  } else if (!rows.length) fold.body.appendChild(S.noteEl('Nothing scheduled for this chat.'));

  function exact(ms) {
    return new Date(ms).toLocaleString([], {
      weekday: 'short', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
    });
  }
  // When it runs next and who made it; then how often; then a failure.
  function meta(r) {
    const when = r.nextRunAtMs && r.status !== 'running' ? 'Next ' + exact(r.nextRunAtMs) : null;
    const failed = r.status === 'failed'
      ? (r.failedInARow > 1 ? 'Failed ' + r.failedInARow + ' times in a row' : 'Last run failed')
        + (r.error ? ': ' + r.error : '')
      : null;
    return [[when, r.createdBy ? 'by ' + r.createdBy : null].filter(Boolean).join(' · '), r.cadence, failed];
  }
  rows.forEach(function(r) {
    let time = null;
    if (r.status === 'running') time = S.elapsedCell(r.startedAt, null, true);
    else if (r.nextRunAtMs) {
      time = S.timeCell(S.untilTime(r.nextRunAtMs));
      time.dataset.openclawNextMs = String(r.nextRunAtMs);
      time.title = exact(r.nextRunAtMs);
    }
    fold.body.appendChild(S.listRow({
      kind: 'openclawScheduledRow', title: r.title, status: r.status === 'completed' ? 'scheduled' : r.status,
      time: time, meta: meta(r), preview: r.message,
    }));
  });
  S.touchFooter(DATA.fetchedAt, DATA.source);

  // The next fill, when the jobs change. One ask per fill; none once the
  // dialog is gone or the Action ended the follow without a fill.
  // While the Gateway is unreachable the Action keeps the request and marks
  // the rows out of date; it fills again when the connection is back. A
  // request that never reaches the Action (Open WebUI itself is down) marks
  // them out of date for good: reopening the dialog reads again. No retries.
  S.schedFills = (S.schedFills || 0) + 1;
  if (DATA.revision != null) {
    S.askAction({ mode: 'scheduled-rows', revision: DATA.revision }).catch(function() {
      S.schedStale('This section is out of date: open the dialog again to update it.');
    });
  }
})();
"""

# One section's error in its place (S.sectionError).
_SECTION_ERROR_JS_TEMPLATE = r"""
(function() {
  const S = window.__openclawStatus;
  if (S && S.sectionError) S.sectionError(__OPENCLAW_SECTION__, __OPENCLAW_ERROR_MESSAGE__);
})();
"""


# The drawer opened from here (an old sub-agent message's toolbar click).
_DRAWER_OPEN_JS_TEMPLATE = r"""
(function() {
  const S = window.__openclawStatus;
  if (S && S.openDrawer) S.openDrawer(Object.assign({ kind: 'child', server: true }, __OPENCLAW_TASK__));
})();
"""

# Whole-drawer error. `KEY`: only the drawer showing that sub-agent.
_DRAWER_ERROR_JS_TEMPLATE = r"""
(function() {
  const MESSAGE = __OPENCLAW_ERROR_MESSAGE__;
  const KEY = __OPENCLAW_TASK_KEY__;
  const S = window.__openclawStatus;
  const root = document.getElementById('openclaw-drawer-root');
  const stream = document.getElementById('openclaw-drawer-stream');
  if (!stream || (KEY && (!root || root.dataset.taskId !== KEY))) return;
  stream.innerHTML = '';
  stream.appendChild(S ? S.errorEl(MESSAGE) : document.createTextNode(MESSAGE));
})();
"""

# One read of the sub-agent (S.fillDrawer); a fill for a closed or other drawer is dropped.
_DRAWER_FILL_JS_TEMPLATE = r"""
(function() {
  const DATA = __OPENCLAW_STATUS_DATA__;
  const S = window.__openclawStatus;
  if (S && S.fillDrawer && document.getElementById('openclaw-drawer-stream')) S.fillDrawer(DATA);
})();
"""


def _json_for_js(data) -> str:
    """JSON for JS source: the one safe substitution point. "<" is escaped to
    \\u003c so a "</script>" value cannot end an enclosing tag."""
    return json.dumps(data).replace("<", "\\u003c")


def _render_modal_open_js(identity: dict) -> str:
    return (_MODAL_OPEN_JS_TEMPLATE.replace("__OPENCLAW_IDENTITY__", _json_for_js(identity))
            .replace("__OPENCLAW_SECTIONS__", _json_for_js([list(s) for s in _DIALOG_SECTIONS])))


def _render_sections_error_js(message: str) -> str:
    return _SECTIONS_ERROR_JS_TEMPLATE.replace("__OPENCLAW_ERROR_MESSAGE__", _json_for_js(message))


def _render_context_fill_js(data: dict) -> str:
    return _CONTEXT_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_limits_fill_js(data: dict) -> str:
    return _LIMITS_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _limits_windows_for(usage, provider) -> list:
    """The active provider's rate-limit windows with a known usedPercent."""
    windows_data = []
    for p in (usage or {}).get("providers", []):
        if p.get("provider") != provider:
            continue
        for w in p.get("windows") or []:
            used = w.get("usedPercent")
            if used is None:
                continue
            windows_data.append({
                "label": w.get("label"),
                "usedPercent": used,
                "resetIn": _relative_time(w.get("resetAt")),
                # Raw ms: rendered client-side in the browser's timezone.
                "resetAtMs": w.get("resetAt"),
            })
        break
    return windows_data


_BILLING_LABELS = {"balance": "Balance", "spend": "Spend", "budget": "Budget"}


def _billing_number(value, unit) -> str:
    if unit == "USD":
        return f"${value:,.2f}"
    return f"{value:g} {unit}" if unit else f"{value:g}"


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _billing_value(row) -> str:
    """A `usage.status` billing row's figure: "$0.00" for a balance or spend,
    "$3.50 of $10.00" for a budget. Empty when the row carries no number."""
    unit = row.get("unit")
    if row.get("type") == "budget":
        used, limit = row.get("used"), row.get("limit")
        if _is_number(used) and _is_number(limit):
            return f"{_billing_number(used, unit)} of {_billing_number(limit, unit)}"
        return ""
    amount = row.get("amount")
    return _billing_number(amount, unit) if _is_number(amount) else ""


def _limits_entry_for(usage, provider):
    """The provider's entry when it has no usable windows (xAI SuperGrok sends
    only plan, summary and billing), or None."""
    for p in (usage or {}).get("providers", []):
        if p.get("provider") != provider:
            continue
        billing = []
        for b in p.get("billing") or []:
            value = _billing_value(b)
            label = b.get("label") or _BILLING_LABELS.get(b.get("type"))
            if label and value:
                billing.append({"label": label, "value": value})
        plan, summary = p.get("plan") or None, p.get("summary") or None
        if not (plan or summary or billing):
            return None
        return {"name": p.get("displayName") or plan or provider, "plan": plan,
                "summary": summary, "billing": billing}
    return None


async def _claude_cli_usage_windows(conn) -> list:
    """Fallback for Claude-CLI-only setups: since OpenClaw 2026.9.1
    (openclaw#129052) `usage.status` never resolves the claude-cli login. The
    gateway-plugins/claude-cli-usage plugin serves `claudeCliUsage.status`."""
    try:
        snapshot = await conn.send_request("claudeCliUsage.status", {}, timeout=10)
    except Exception as ex:
        pipe_log(f"[status-action] claudeCliUsage.status unavailable: {ex}")
        return []
    if (snapshot or {}).get("error"):
        pipe_log(f"[status-action] claudeCliUsage.status: {snapshot['error']}")
    return _limits_windows_for({"providers": [snapshot or {}]}, "anthropic")


# Child run status in the words the section and drawer use.
_SUBAGENT_STATUS_WORDS = {"done": "completed", "killed": "cancelled", "timeout": "timed_out"}
_RUNTIME_CONTEXT_MARKER_RE = re.compile(r"^<<<(?:BEGIN|END)_OPENCLAW_INTERNAL_CONTEXT>>>$", re.M)
_SUBAGENT_TASK_HEADER_RE = re.compile(r"^\[Subagent Task\][ \t]*$", re.M)


def _subagent_status(status):
    return _SUBAGENT_STATUS_WORDS.get(status, status)


def _subagent_task_text(text):
    """The task out of a spawn's first message ("[Subagent Context] ...
    [Subagent Task] <task> Begin. ..."), or None."""
    parts = _SUBAGENT_TASK_HEADER_RE.split(text) if isinstance(text, str) else []
    if len(parts) < 2:
        return None
    task = _RUNTIME_CONTEXT_MARKER_RE.sub("", parts[-1])
    task = _without_task_suffix(task).strip()
    return task or None


# The instruction the Gateway adds after a spawn's task.
_TASK_SUFFIX = "Begin. Execute the assigned task to completion."
_TASK_SUFFIX_WORDS = "Begin. Execute the assigned task"
_TASK_SUFFIX_MIN = len("Begin.")
# What a cut preview ends in: the Gateway's "..." or "…".
_CUT_MARK_RE = re.compile(r"(?:\.\.\.|…)\s*$")


def _without_task_suffix(text: str) -> str:
    """`text` up to the closing instruction, which a preview may cut off anywhere (2026.11.5's longer
    spawn preamble pushes it past sessions.preview's maxChars): any start of it at the end of a line
    goes, and a task that merely ends in the word does not (the instruction follows a blank line)."""
    whole = text.split(_TASK_SUFFIX_WORDS, 1)[0]
    if whole != text:
        return whole
    bare = _CUT_MARK_RE.sub("", text)
    for n in range(len(_TASK_SUFFIX), _TASK_SUFFIX_MIN - 1, -1):
        head = bare[:-n] if bare.endswith(_TASK_SUFFIX[:n]) else None
        if head is not None and head.endswith("\n\n"):
            return head
    return text


# A spawn message in any whitespace form: lastMessagePreview flattens it.
_SUBAGENT_SPAWN_RE = re.compile(
    r"^\s*(?:<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\s*)?\[Subagent Context\].*\[Subagent Task\]", re.S)


def _is_spawn_message(text):
    return isinstance(text, str) and bool(_SUBAGENT_SPAWN_RE.match(text))


def _subagent_task_texts(previews_resp):
    """{child key: task text} from sessions.preview; a long child's first
    message may be gone from it."""
    out = {}
    for p in (previews_resp or {}).get("previews") or []:
        for item in p.get("items") or []:
            text = _subagent_task_text(item.get("text")) if item.get("role") == "user" else None
            if text and p.get("key"):
                out[p["key"]] = text
                break
    return out


def _run_error_text(error):
    """A run's error, readable: a provider's JSON body becomes "<status>: <message>"."""
    text = str(error or "").strip()
    try:
        body = json.loads(text) if text.startswith("{") else None
    except ValueError:
        body = None
    if isinstance(body, dict):
        inner = body.get("error")
        message = inner.get("message") if isinstance(inner, dict) else inner
        if isinstance(message, str) and message.strip():
            status = body.get("status") or (inner.get("code") if isinstance(inner, dict) else None)
            text = f"{status}: {message.strip()}" if status else message.strip()
    return text[:500] or None


def _subagent_error(run_error, summary):
    """A failed child's error: its run's own first, then `lastRunError`, whose
    canned copy can name the wrong cause (ELI-277)."""
    if run_error and summary and run_error not in summary:
        return f"{run_error} (Gateway: {summary})"
    return run_error or summary


def _subagent_row(row, task_text=None, latest=None):
    """One Subagents row from a child session row (ELI-155). An ended child's
    result is `latest` only: the list's copy is flattened and lags, so it would
    read differently after a reopen (ELI-264)."""
    status = _subagent_status(row.get("status"))
    if status is None and (row.get("endedAt") or row.get("gone")):
        # A visible spawn has no run status; a gone child ended unread.
        status = "ended"
    run_error = _run_error_text(row.get("runError"))
    live = status in _LIVE_SUBAGENT_STATUSES
    preview = (row.get("lastMessagePreview") or latest) if live else latest
    if preview and (_is_spawn_message(preview) or _SUBAGENT_SPAWN_HEAD_RE.match(preview)):
        # Just spawned: the newest message is still the task (ELI-119).
        preview = None
    return {
        "id": row["key"],
        "title": (row.get("label") or "").strip() or (_short_title(task_text) if task_text else row["key"]),
        "task": task_text,
        "status": status,
        "progressSummary": preview if live else None,
        "terminalSummary": preview if not live else None,
        "error": _subagent_error(run_error, row.get("lastRunError")),
        "childSessionKey": row["key"],
        "startedAt": row.get("startedAt"),
        # Live: none, though the row can carry its run's end before its status says so. No end
        # time kept: stop at the last update.
        "endedAt": None if live else (row.get("endedAt") or row.get("updatedAt")),
    }


_LIVE_SUBAGENT_STATUSES = ("running", "queued")
# How many sub-agents of each kind the section lists, newest first (ELI-152).
_SUBAGENT_LIST_CAP = 20


def _is_child_of(row, parent_key):
    """A session the parent spawned. `spawnedBy` keeps ended children only 30
    minutes, so the whole list is read (ELI-152)."""
    return row.get("key") not in (None, parent_key) and parent_key in (
        row.get("spawnedBy"), row.get("parentSessionKey"))


def _subagent_final(row):
    """A child row that will not change: its run ended."""
    if not row:
        return False
    status = _subagent_status(row.get("status"))
    return status not in _LIVE_SUBAGENT_STATUSES and bool(status or row.get("endedAt") or row.get("gone"))


# `agent.wait` statuses, as a session row's (ELI-276).
_RUN_WAIT_STATUSES = {"ok": "done", "error": "failed", "aborted": "killed"}


async def _ended_child_row(conn, parent, key, run):
    """A gone child's row (cleanup "delete"), from its run while the Gateway
    holds it, else a bare ended row."""
    row = {"key": key, "spawnedBy": parent, "gone": True,
           **({"label": run["label"]} if run.get("label") else {})}
    if run.get("runId"):
        try:
            ended = await conn.send_request("agent.wait", dict(runId=run["runId"], timeoutMs=0), timeout=5)
        except Exception as ex:
            pipe_log(f"[status-action] agent.wait (child {key}) failed: {ex}")
            ended = None
        status = _RUN_WAIT_STATUSES.get((ended or {}).get("status"))
        if status:
            row.update(status=status, startedAt=ended.get("startedAt"), endedAt=ended.get("endedAt"))
            if ended.get("error"):
                row["runError"] = ended["error"]
    return row


async def _lookup_child(conn, key):
    """One child session's row, by its key."""
    try:
        resp = await conn.send_request("sessions.list", dict(search=key.rsplit(":", 1)[-1], limit=10), timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] sessions.list (child {key}) failed: {ex}")
        return None
    return next((r for r in (resp or {}).get("sessions") or [] if r.get("key") == key), None)


def _running_row(desc_task):
    """The described session has a run: `hasActiveRun` stays set through a
    `sessions_yield` gap, unlike its status."""
    if desc_task.cancelled() or desc_task.exception() is not None:
        return False
    return bool(((desc_task.result() or {}).get("session") or {}).get("hasActiveRun"))


async def _resolved(value):
    return value


def _subagent_started(row):
    return row.get("startedAt") or row.get("createdAt") or row.get("updatedAt") or 0


# How much of an Agent call's task and result its detail shows.
_AGENT_TEXT_MAX = 4000


def _owui_branch(chat):
    """The messages of a stored chat's current branch, oldest first."""
    history = (chat or {}).get("history") or {}
    messages = history.get("messages") or {}
    branch, seen, mid = [], set(), history.get("currentId")
    while mid and mid not in seen and mid in messages:
        seen.add(mid)
        branch.append(messages[mid])
        mid = messages[mid].get("parentId")
    return branch[::-1]


def _card_text(item):
    out = (item or {}).get("output")
    if isinstance(out, list):
        return "".join(str(p.get("text") or "") for p in out if isinstance(p, dict))
    return out if isinstance(out, str) else ""


def _agent_call_rows(chat):
    """The chat's in-process Agent calls, newest first, from its tool cards
    (ELI-152): the Gateway never lists them. "launched" is a background agent."""
    rows = []
    for msg in _owui_branch(chat):
        output = msg.get("output") or []
        results = {o.get("call_id"): o for o in output if o.get("type") == "function_call_output"}
        for item in output:
            name = item.get("name") or ""
            if item.get("type") != "function_call" or not _is_agent_tool(name.replace(TOOL_ERROR_MARK, "")):
                continue
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {}
            args = args if isinstance(args, dict) else {}
            result = results.get(item.get("call_id") or item.get("id"))
            text = _card_text(result).strip()
            if TOOL_ERROR_MARK in name:
                state = "failed"
            elif result is None:
                state = "cut off" if msg.get("done") else "running"
            elif text.startswith(TOOL_NO_RESULT_NOTE):
                state = "cut off"
            elif text.startswith(_AGENT_LAUNCHED_PREFIX):
                state = "launched"
            else:
                state = "returned"
            ts = msg.get("timestamp")
            prompt = args.get("prompt")
            rows.append({
                "id": item.get("call_id") or item.get("id"),
                "title": str(args.get("description") or args.get("subagent_type") or _AGENT_TOOL_NAME),
                "subagentType": args.get("subagent_type"),
                "state": state,
                "startedAt": int(ts * 1000) if isinstance(ts, (int, float)) else None,
                # Shown in its detail (ELI-155), capped.
                "task": prompt[:_AGENT_TEXT_MAX] if isinstance(prompt, str) and prompt.strip() else None,
                "result": text[:_AGENT_TEXT_MAX] if result is not None and text else None,
                "replyDone": bool(msg.get("done")),
            })
    return rows[::-1]


# The newest messages In-process agents and Background read, so time does not grow with the chat.
_RECENT_MESSAGES = 40


async def _recent_branch(current_id, links, read_rows, read_blob_message, limit=_RECENT_MESSAGES,
                         chat_id=None):
    """The last `limit` messages of a chat's branch, chat-shaped. A reply this
    process's Pipe is streaming lists what it shows so far."""
    order, blob, seen, mid = [], {}, set(), current_id
    while mid and mid not in seen and len(order) < limit:
        seen.add(mid)
        if mid in links:
            parent = links[mid]
        else:
            msg = await read_blob_message(mid)
            if not isinstance(msg, dict):
                break
            blob[mid] = msg
            parent = msg.get("parentId")
        order.append(mid)
        mid = parent
    with_rows = [m for m in order if m not in blob]
    rows = await read_rows(with_rows) if with_rows else {}
    # Open WebUI saves a reply's calls only when it ends (ELI-186).
    for m in order:
        msg = blob.get(m) or rows.get(m)
        if isinstance(msg, dict) and msg.get("role") == "assistant" and not msg.get("done"):
            live = _live_reply_output(chat_id, m)
            if live is not None:
                blob[m] = {**msg, "output": live}
    messages = {m: {**(blob.get(m) or rows.get(m)), "id": m} for m in order if blob.get(m) or rows.get(m)}
    return {"history": {"currentId": current_id, "messages": messages},
            "truncated": bool(mid) and mid not in seen}


async def _recent_of_chat(chat, limit=_RECENT_MESSAGES, chat_id=None):
    """`_recent_branch` of a chat already read whole."""
    if not isinstance(chat, dict):
        return chat
    history = chat.get("history") or {}
    msgs = history.get("messages") or {}

    async def read_rows(ids):
        return {i: msgs[i] for i in ids if isinstance(msgs.get(i), dict)}

    async def no_blob(_mid):
        return None
    links = {k: v.get("parentId") for k, v in msgs.items() if isinstance(v, dict)}
    return {**chat, **await _recent_branch(history.get("currentId"), links, read_rows, no_blob, limit, chat_id)}


async def _load_owui_recent(chat_id, user_id, limit=_RECENT_MESSAGES):
    """The chat's last `limit` messages from Open WebUI's message rows, when
    it is this user's. Building the whole chat costs about 14x its JSON
    (ELI-115). None on failure."""
    try:
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        from open_webui.models.chat_messages import ChatMessage
    except Exception:
        return await _recent_of_chat(await _load_owui_chat(chat_id, user_id), limit, chat_id)
    prefix = f"{chat_id}-"
    try:
        async with get_async_db_context() as db:
            head = (await db.execute(select(Chat.user_id, Chat.current_message_id)
                                     .where(Chat.id == chat_id))).first()
            if head is None or head[0] != user_id:
                return None
            current = head[1] or (await db.execute(
                select(Chat.chat[("history", "currentId")]).where(Chat.id == chat_id))).scalar()
            links = {rid[len(prefix):]: parent for rid, parent in (await db.execute(
                select(ChatMessage.id, ChatMessage.parent_id).where(ChatMessage.chat_id == chat_id))).all()
                if isinstance(rid, str) and rid.startswith(prefix)}

            async def read_rows(ids):
                result = await db.execute(
                    select(ChatMessage.id, ChatMessage.parent_id, ChatMessage.role, ChatMessage.output,
                           ChatMessage.done, ChatMessage.created_at)
                    .where(ChatMessage.id.in_([prefix + i for i in ids])))
                return {rid[len(prefix):]: {"parentId": parent, "role": role, "output": output or [],
                                            "done": done, "timestamp": created}
                        for rid, parent, role, output, done, created in result.all()}

            async def read_blob_message(mid):
                return (await db.execute(select(Chat.chat[("history", "messages", mid)])
                                         .where(Chat.id == chat_id))).scalar()
            return await _recent_branch(current, links, read_rows, read_blob_message, limit, chat_id)
    except Exception as ex:
        pipe_log(f"[status-action] could not read the chat's recent messages: {ex}")
        return None


async def _owui_chat_title(chat_id, user_id):
    """The chat's title when it is this user's: one row, two columns."""
    try:
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
    except Exception:
        chat = await _load_owui_chat(chat_id, user_id)
        return chat.get("title") if isinstance(chat, dict) else None
    try:
        async with get_async_db_context() as db:
            row = (await db.execute(select(Chat.title, Chat.user_id).where(Chat.id == chat_id))).first()
    except Exception as ex:
        pipe_log(f"[status-action] could not read the chat's title: {ex}")
        return None
    return row[0] if row is not None and row[1] == user_id else None


async def _load_owui_chat(chat_id, user_id):
    """The chat as Open WebUI stores it when it is this user's, else None."""
    try:
        from open_webui.models.chats import Chats
        row = Chats.get_chat_by_id(chat_id)
        if asyncio.iscoroutine(row):
            row = await row
    except Exception as ex:
        pipe_log(f"[status-action] could not read the chat for its Agent calls: {ex}")
        return None
    if row is None or getattr(row, "user_id", None) != user_id:
        return None
    return getattr(row, "chat", None)


def _render_subagents_fill_js(data: dict) -> str:
    return _SUBAGENTS_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_background_fill_js(data: dict) -> str:
    return _BACKGROUND_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_scheduled_fill_js(data: dict) -> str:
    return _SCHEDULED_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


# The Scheduled rows are kept but may be old: the Gateway is unreachable.
_SCHEDULED_STALE_TEXT = "Out of date: the Gateway is unreachable. This updates when it is back."
_SCHEDULED_STALE_JS = r"""
(function() {
  const S = window.__openclawStatus;
  if (S && S.schedStale) S.schedStale(__OPENCLAW_TEXT__);
})();
"""


def _render_scheduled_stale_js() -> str:
    return _SCHEDULED_STALE_JS.replace("__OPENCLAW_TEXT__", _json_for_js(_SCHEDULED_STALE_TEXT))


async def _changed_or_ended(changed: asyncio.Event, dialog: dict, superseded: asyncio.Event) -> bool:
    """Wait for `changed` (a `cron` event, a reconnect, a close of the
    connection), the dialog's end, or a newer ask for the same dialog
    (`superseded`); True only for a change to an open dialog this ask still follows."""
    waits = [asyncio.ensure_future(changed.wait()), asyncio.ensure_future(dialog["closed"].wait()),
             asyncio.ensure_future(superseded.wait())]
    try:
        await asyncio.wait(waits, timeout=max(dialog["expires"] - time.time(), 0),
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waits:
            w.cancel()
    return changed.is_set() and not dialog["closed"].is_set() and not superseded.is_set()


def _shared_describe_future() -> asyncio.Future:
    """The open's sessions.describe, for the Thinking section. A chat on its own model never awaits it, so a
    failure is marked seen as soon as it settles (no "exception was never retrieved")."""
    future = asyncio.get_running_loop().create_future()
    future.add_done_callback(lambda f: f.cancelled() or f.exception())
    return future


def _relay_outcome(source: asyncio.Future, target: asyncio.Future) -> None:
    """Copy a finished future's outcome (result, exception or cancel) to another, unless it is already set."""
    if target.done():
        return
    if source.cancelled():
        target.cancel()
    elif source.exception() is not None:
        target.set_exception(source.exception())
    else:
        target.set_result(source.result())


def _render_thinking_fill_js(data: dict) -> str:
    return _THINKING_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js({"unset": UNSET, **data}))


def _render_agents_fill_js(data: dict) -> str:
    return _AGENTS_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_section_error_js(section: str, message: str) -> str:
    """One section's error in its place; the others keep what they show."""
    return (_SECTION_ERROR_JS_TEMPLATE.replace("__OPENCLAW_SECTION__", _json_for_js(section))
            .replace("__OPENCLAW_ERROR_MESSAGE__", _json_for_js(message)))


# The dialog's sections in order: id suffix and title.
_DIALOG_SECTIONS = (
    ("context", "Context"),
    ("thinking", "Thinking level"),
    ("limits", "Rate limits"),
    ("background", "Background"),
    ("scheduled", "Scheduled"),
    ("subagents", "Subagents"),
    ("agents", "In-process agents"),
)
# The sections the Gateway fills.
_GATEWAY_SECTIONS = ("context", "limits", "background", "scheduled", "subagents")


# ---------------------------------------------------------------------------
# Open Status dialogs (ELI-163) by id, in this process only. The page sets
# `closed` on dismiss so nothing is read for a dialog nobody looks at.

_open_dialogs: dict = {}


def _dialog_open(user_id: str, session_key: str) -> tuple:
    now = time.time()
    for k in [k for k, d in _open_dialogs.items() if d["expires"] < now]:
        _open_dialogs.pop(k, None)
    dialog_id = uuid.uuid4().hex
    dialog = {"user": user_id, "session": session_key, "closed": asyncio.Event(),
              "expires": now + _DIALOG_FOLLOW_MAX_S, "rows": [], "total": 0,
              "pending": False, "tapped": False, "subagents_sent": None, "sched_stop": None}
    _open_dialogs[dialog_id] = dialog
    return dialog_id, dialog


# A dialog's own polls (background rows every 5 s, the sub-agent drawer every
# 2.5 s) would write a log line each for as long as it is open. They are logged
# once per mode and dialog per window, with the count of the others in it, so a
# flood is still countable by mode (ELI-600) without a line per poll.
_POLL_MODES = frozenset({"background-rows", "subagent-detail", "scheduled-rows"})
_POLL_LOG_WINDOW_S = 60
_poll_log: dict = {}


def _log_request(mode: str, dialog_id) -> None:
    tag = f"[status-action] request mode={mode} dialog={str(dialog_id or '-')[:8]}"
    if mode not in _POLL_MODES:
        pipe_log(tag)
        return
    now = time.time()
    key = (mode, dialog_id)
    for k in [k for k, v in _poll_log.items() if now - v["at"] > _POLL_LOG_WINDOW_S]:
        skipped = _poll_log.pop(k)["skipped"]
        if skipped:
            pipe_log(f"[status-action] request mode={k[0]} dialog={str(k[1] or '-')[:8]} (+{skipped} more in the last minute)")
    seen = _poll_log.get(key)
    if seen is None:
        _poll_log[key] = {"at": now, "skipped": 0}
        pipe_log(tag)
    else:
        seen["skipped"] += 1


def _for_dialog(code: str, dialog_id) -> str:
    """`code` as one that runs only on the page showing dialog `dialog_id`.
    Open WebUI emits to every page of the user, so each fill names its dialog:
    a page with no dialog, or another one, ignores it (ELI-600)."""
    return ("(function(){const S=window.__openclawStatus;"
            f"if(!S||!S.identity||(S.current&&!S.current())||S.identity.dialogId!=={_json_for_js(dialog_id)})return;"
            f"{code}\n}})();")


def _dialog_emitter(__event_emitter__, dialog_id):
    async def emit(code):
        await __event_emitter__({"type": "execute", "data": {"code": _for_dialog(code, dialog_id)}})
    return emit


def _dialog_of(body: dict, user_id: str):
    """The caller's own open dialog the request names, else None."""
    dialog = _open_dialogs.get(body.get("dialogId") or "")
    return dialog if dialog and dialog["user"] == user_id else None


def _subagent_previews(previews_resp) -> tuple:
    """({key: task}, {key: newest message}) from sessions.preview."""
    latest = {}
    for p in (previews_resp or {}).get("previews") or []:
        texts = [i.get("text") for i in p.get("items") or [] if isinstance(i.get("text"), str) and i["text"].strip()]
        if p.get("key") and texts and not _subagent_task_text(texts[-1]) and not _SUBAGENT_SPAWN_HEAD_RE.match(texts[-1]):
            latest[p["key"]] = texts[-1].strip()
    return _subagent_task_texts(previews_resp), latest


# A spawn message starts with its context lines; a preview that was cut keeps that start and loses the task.
_SUBAGENT_SPAWN_HEAD_RE = re.compile(r"^\s*(?:<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\s*)?\[Subagent Context\]")
# What the history read for a cut preview may cost: a child's whole history, oldest first, up to this many bytes.
_CUT_PREVIEW_HISTORY_BYTES = 512 * 1024
_USER_ROLE = "user"


def _cut_spawn_keys(previews_resp, texts) -> list:
    """Children whose preview starts with their spawn message but holds no task: sessions.preview returns at most
    800 characters per item, and 2026.12.15's longer spawn preamble puts the task past them (ELI-441)."""
    keys = []
    for p in (previews_resp or {}).get("previews") or []:
        key = p.get("key")
        first = next((i.get("text") for i in p.get("items") or []
                      if i.get("role") == _USER_ROLE and isinstance(i.get("text"), str)), None)
        if key and key not in texts and first and _SUBAGENT_SPAWN_HEAD_RE.match(first):
            keys.append(key)
    return keys[:_SUBAGENT_LIST_CAP]


def _first_user_task(messages) -> str | None:
    """A child's first user message when the history shows it bare: 2026.12.15 `chat.history` of a CLI child keeps the
    task alone, with no wrapped prompt in its projection. A message that is itself spawn context is not a task."""
    for m in messages or []:
        if m.get("role") != _USER_ROLE:
            continue
        text = "\n".join(_message_text_blocks(m)).strip()
        return None if not text or _SUBAGENT_SPAWN_HEAD_RE.match(text) else text
    return None


async def _cut_spawn_tasks(conn, previews_resp, texts) -> dict:
    """{child key: task} for the children `_cut_spawn_keys` finds, from the child's own history (which shows the bare
    task and keeps the wrapped prompt in its projection, as the drawer reads it). A child whose history is empty or
    unreadable is left out; its title falls back to the parent's recorded spawn."""
    keys = _cut_spawn_keys(previews_resp, texts)
    if not keys:
        return {}

    async def one(key):
        try:
            messages, whole = await _read_child_history(conn, key, _CUT_PREVIEW_HISTORY_BYTES, all_pages=True)
        except Exception as ex:  # noqa: BLE001
            pipe_log(f"[status-action] child history (cut preview) failed: {ex}")
            return key, None
        # A read that did not reach the history's start has no first message: its oldest is a later turn.
        return key, _spawn_task_of(messages) or (_first_user_task(messages) if whole else None)

    return {k: t for k, t in await asyncio.gather(*(one(k) for k in keys)) if t}


# ---------------------------------------------------------------------------
# The Scheduled section: the automations bound to this chat, read-only.
#
# `cron.list` takes `sessionKey` from OpenClaw 2026.10.5: the Gateway then
# lists the jobs its own binding rule ties to that session
# (resolveCronJobBoundSessionKeys): sessionTarget "session:<key>"; the job's
# `sessionKey` (the session a "current" job was made in, or one given at
# creation, any target); and the session of the conversation it came from
# (`sourceConversation`, not in the public job). "main" binds to the agent's
# main session and "isolated"/"current" to `cron:<jobId>`, never a chat.
#
# One read per session, shared by every dialog of that chat, kept until the
# Gateway's `cron` event (a job added, changed, removed, started or
# finished) or a socket gap moves the connection's `cron_revision`.

# The page's ask for the section's next fill (`_run_scheduled_rows`).
_SCHEDULED_ROWS_MODE = "scheduled-rows"
# The Thinking level section's save (`_save_thinking_default`).
THINKING_DEFAULT_MODE = "thinking-default"
# The Thinking section's Gateway reads (ELI-652): how long each may take, and the models.list view that keeps
# the current model's row with its metadata.
_THINKING_READ_TIMEOUT_S = 5
_THINKING_CATALOG_VIEW = "configured"
# Where the Thinking section's levels came from (`_gateway_thinking`).
THINKING_ADVERTISED = "advertised"
THINKING_EMPTY = "empty"
THINKING_UNLISTED = "unknown"
THINKING_UNAVAILABLE = "unavailable"
# A page of `cron.list`: the Gateway's largest `limit`.
_CRON_PAGE_LIMIT = 200
# A job's message as its row shows it: the first line, at most this long.
_SCHEDULED_MESSAGE_MAX = 200

# session key -> (connection, cron_revision, jobs)
_scheduled_cache: dict = {}
# Chats whose jobs are kept at once.
_SCHEDULED_CACHE_MAX = 256


def _cron_token(conn):
    """The revision a page holds: the connection's own id and its count, or
    None for a connection without them (a Pipe older than this Action)."""
    epoch, revision = getattr(conn, "cron_epoch", None), getattr(conn, "cron_revision", None)
    return f"{epoch}:{revision}" if isinstance(epoch, str) and isinstance(revision, int) else None


async def _cron_pages(conn, params: dict) -> list:
    jobs, offset = [], 0
    while True:
        page = (await conn.send_request("cron.list", dict(
            params, limit=_CRON_PAGE_LIMIT, offset=offset, includeDeliveryPreviews=False), timeout=5)) or {}
        batch = page.get("jobs") or []
        jobs += batch
        nxt = page.get("nextOffset")
        if not page.get("hasMore") or not isinstance(nxt, int) or nxt <= offset or not batch:
            return jobs
        offset = nxt


async def _read_scheduled(conn, session_key: str) -> "list | None":
    """The enabled automations bound to the session, or None when this
    Gateway has no `cron.list`."""
    token = _cron_token(conn)
    cached = _scheduled_cache.get(session_key)
    if cached and cached[0] is conn and cached[1] == token:
        return cached[2]
    try:
        jobs = await _cron_pages(conn, dict(sessionKey=session_key))
    except Exception as ex:
        if _is_unknown_method(ex):
            return None
        raise
    jobs = [j for j in jobs if j.get("enabled", True)]
    # Only the current connection's reads at the current revision are kept,
    # and at most _SCHEDULED_CACHE_MAX of them (the oldest go first).
    for k in [k for k, v in _scheduled_cache.items() if v[0] is not conn or v[1] != token]:
        _scheduled_cache.pop(k, None)
    _scheduled_cache.pop(session_key, None)
    while len(_scheduled_cache) >= _SCHEDULED_CACHE_MAX:
        _scheduled_cache.pop(next(iter(_scheduled_cache)))
    _scheduled_cache[session_key] = (conn, token, jobs)
    return jobs


# One, several, and its length in seconds.
_DURATION_UNITS = (("day", "days", 86_400), ("h", "h", 3_600), ("min", "min", 60), ("s", "s", 1))


def _duration_text(ms) -> str:
    """"30 min", "2 h", "1 h 30 min", "3 days"; seconds only under a minute."""
    rest, parts = int(ms // 1000), []
    for one, several, size in _DURATION_UNITS:
        n, rest = divmod(rest, size)
        if n and (size > 1 or not parts):
            parts.append(f"{n} {several if n > 1 else one}")
    return " ".join(parts) or "0 s"


# OpenClaw's schedule kinds and the payload kind that carries a message.
_SCHEDULE_ONCE, _SCHEDULE_EVERY, _SCHEDULE_CRON = "at", "every", "cron"
_SCHEDULE_STREAM, _SCHEDULE_EVENT = "stream", "event"
_PAYLOAD_AGENT_TURN = "agentTurn"


def _cadence(schedule: dict) -> tuple:
    """(recurring, how) for a job's schedule: once, every N, a cron line, or events."""
    kind = schedule.get("kind")
    if kind == _SCHEDULE_ONCE:
        return False, "Once"
    every = schedule.get("everyMs")
    if kind == _SCHEDULE_EVERY and isinstance(every, (int, float)) and every > 0:
        return True, f"Every {_duration_text(every)}"
    if kind == _SCHEDULE_CRON and schedule.get("expr"):
        tz = f" ({schedule['tz']})" if schedule.get("tz") else ""
        return True, f"Cron {schedule['expr']}{tz}"
    if kind == _SCHEDULE_STREAM:
        return True, "On a command's output"
    if kind == _SCHEDULE_EVENT:
        return True, f"On {schedule['source']} events" if schedule.get("source") else "On events"
    return True, "Recurring"


def _job_message(payload: dict) -> str | None:
    """The first line of what the job sends: an agent turn's message, a
    system event's text; a script has none to show."""
    text = payload.get("message") if payload.get("kind") == _PAYLOAD_AGENT_TURN else payload.get("text")
    if not isinstance(text, str):
        return None
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return first[:_SCHEDULED_MESSAGE_MAX] or None


# "agent:<agent id>:<rest>", and the rest of an agent's main session key.
_AGENT_SESSION_KEY_RE = re.compile(r"^agent:([^:]+):(.+)$")
_MAIN_SESSION_NAME = "main"


def _job_creator(job: dict, session_key: str, user_id: str) -> str | None:
    """Who made the job, from its owner session, said without another
    person's ids: this chat, another chat of the same user, the agent's main
    session, or another session."""
    owner = (job.get("owner") or {}).get("sessionKey")
    if not isinstance(owner, str) or not owner:
        return None
    if owner == session_key:
        return "this chat"
    m = _AGENT_SESSION_KEY_RE.match(owner)
    if m:
        agent, rest = m.groups()
        if rest.startswith(f"openwebui-{user_id}-"):
            return "another chat of yours"
        if rest == _MAIN_SESSION_NAME:
            return f"the {agent} agent's main session"
    return "another session"


def _scheduled_row(job: dict, session_key: str, user_id: str) -> dict:
    state = job.get("state") or {}
    recurring, how = _cadence(job.get("schedule") or {})
    status = _job_status(job)
    return {
        "id": job.get("id"),
        "title": (job.get("displayName") or job.get("name") or "").strip() or "Automation",
        "status": status,
        "nextRunAtMs": job.get("nextRunAtMs") or state.get("nextRunAtMs"),
        "startedAt": state.get("runningAtMs") if status == "running" else None,
        "recurring": recurring,
        "cadence": how,
        "message": _job_message(job.get("payload") or {}),
        "createdBy": _job_creator(job, session_key, user_id),
        "error": state.get("lastError") if status == "failed" else None,
        "failedInARow": state.get("consecutiveErrors") or 0,
    }


def _scheduled_rows(jobs, session_key: str, user_id: str) -> dict:
    """None `jobs`: not readable, which the section says (never "0")."""
    if jobs is None:
        return {"available": False, "rows": [], "total": 0}
    rows = sorted((_scheduled_row(j, session_key, user_id) for j in jobs),
                  key=lambda r: (r["status"] not in _LIVE_TASK_STATUSES, r["nextRunAtMs"] or float("inf")))
    return {"available": True, "rows": rows, "total": len(rows)}


async def _scheduled_data(conn, jobs_task, session_key: str, user_id: str, source: str) -> dict:
    """The Scheduled section's fill, with the revision its follow waits past."""
    token = _cron_token(conn)
    try:
        jobs = await jobs_task
        error = None
    except Exception as ex:
        pipe_log(f"[status-action] cron.list (scheduled) failed: {ex}")
        jobs, error = None, f"Could not read this chat's automations: {ex}"
    return {**_scheduled_rows(jobs, session_key, user_id), "error": error, "source": source,
            "revision": token,
            "fetchedAt": int(time.time() * 1000)}


async def _background_data(tasks_task, chat_task, session_key: str, source: str) -> dict:
    """The Background section's fill; a failed Gateway read says so and the rest
    shows. The chat's automations are the Scheduled section's; their runs are
    listed here."""
    errors = []
    try:
        tasks = await tasks_task
    except Exception as ex:
        pipe_log(f"[status-action] sessions.processes.list failed: {ex}")
        tasks = []
        errors.append(f"Could not read background tasks: {ex}")
    chat = await chat_task
    data = _background_rows(tasks, _agent_call_rows(chat), session_key, commands=_exec_commands(chat))
    return {**data, "errors": errors, "source": source, "fetchedAt": int(time.time() * 1000), "error": None}


# ---------------------------------------------------------------------------
# The Background section (ELI-163). Read at open; the page polls while a row runs.

# Task kinds the section lists, as row labels. Sub-agents and upkeep go elsewhere.
_BACKGROUND_KINDS = {
    "exec": "Command",
    "image_generation": "Image",
    "music_generation": "Music",
    "video_generation": "Video",
    "automation_run": "Automation",
}
# Finished items kept, newest first; running ones always show.
_BACKGROUND_FINISHED_CAP = 5
_LIVE_TASK_STATUSES = ("running", "queued")
# "Command still running (session good-lagoon, pid 2816)": the session is the task's sourceId.
_EXEC_SESSION_RE = re.compile(r"\(session ([\w.-]+)")


def _is_unknown_method(ex: Exception) -> bool:
    return "unknown method" in str(ex).lower()


async def _read_background_tasks(conn, session_key: str) -> "list | None":
    """This session's background commands as task rows, from
    `sessions.processes.list`. None when the Gateway has none."""
    try:
        resp = await conn.send_request("sessions.processes.list", dict(key=session_key), timeout=5)
    except Exception as ex:
        if _is_unknown_method(ex):
            return None
        raise
    return [_process_task(p, session_key) for p in (resp or {}).get("processes") or []]


# 2026.11.5 names a process `<exec session>:<hash>`; the exec card (`(session good-lagoon, pid N)`) has the session only.
_PROCESS_ID_SEPARATOR = ":"


def _exec_session_of(process_id):
    """The exec session a process id names: the id itself up to 2026.10, its part before the colon from 2026.11.5."""
    return process_id.split(_PROCESS_ID_SEPARATOR, 1)[0] if isinstance(process_id, str) else process_id


# A 2026.10 process's status as a task's.
_PROCESS_STATUSES = {"running": "running", "completed": "completed", "failed": "failed", "killed": "cancelled"}


def _process_task(process: dict, session_key: str) -> dict:
    """One `sessions.processes.list` row as a task row (`_task_row`)."""
    lines = [ln for ln in (_clean_line(ln) for ln in (process.get("tail") or "").splitlines()) if ln]
    status = _PROCESS_STATUSES.get(process.get("status"), process.get("status"))
    if status == "completed" and process.get("exitCode") not in (None, 0):
        status = "failed"    # 2026.10.5 says "completed" for any exit code (ELI-232)
    return {
        "id": process.get("processId"), "kind": "exec", "sourceId": _exec_session_of(process.get("processId")),
        "sessionKey": session_key, "title": process.get("name") or "",
        "status": status,
        "startedAt": process.get("startedAt"), "endedAt": process.get("endedAt"),
        "terminalSummary": lines[-1] if lines else None,
        "exitCode": process.get("exitCode"), "exitSignal": process.get("exitSignal"),
    }


# A terminal's color and cursor codes, and other control characters.
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|[\x00-\x08\x0b-\x1f\x7f]")
_LINE_MAX = 120


def _clean_line(text: str) -> str:
    """One line of output as plain text: no terminal codes, one space
    between words, cut at _LINE_MAX."""
    line = " ".join(_ANSI_RE.sub("", str(text or "")).split())
    return line if len(line) <= _LINE_MAX else line[:_LINE_MAX - 1].rstrip() + "…"


# ELI-232: how a command without a title reads: setup steps and wrappers skipped.
_SETUP_WORDS = {"cd", "pushd", "popd", "export", "set", "unset", "source", ".", "umask", "trap", "shopt",
                "true", ":", "ulimit", "alias"}
_WRAPPER_WORDS = {"setsid", "nohup", "exec", "env", "time", "nice", "stdbuf"}
_SCRIPT_FLAGS = {"-c", "-e", "--eval"}
_INTERPRETER_RE = re.compile(r"(python[\d.]*|node|bun|deno|perl|ruby|php|bash|sh|zsh|dash)$")
_COMPOUND_WORDS = {"for", "while", "until", "if", "case", "select"}
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SHORT_COMMAND_MAX = 80


def _short_command(command: str) -> str:
    """The first working command in a few words: `cd /x && python3 -c "..."`
    reads "python3 -c …". Empty when it only sets up the shell."""
    lex = shlex.shlex(command or "", posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    words: list = []
    cut = False
    try:
        for tok in lex:
            if tok and set(tok) <= set("();<>|&\n"):
                if words and words[0] not in _SETUP_WORDS:
                    if tok.startswith("<<"):
                        cut = True
                    elif tok.startswith((">", "<")) and words[-1].isdigit() and words[-1] + tok in command:
                        words.pop()    # 2>/dev/null: the 2 is the redirect's
                    break
                words = []
                if tok.startswith(("<", ">")):
                    break
                continue
            if not words and (_ASSIGNMENT_RE.match(tok) or tok in _WRAPPER_WORDS):
                continue
            if not words and tok == "timeout":
                words.append(tok)
                continue
            if words == ["timeout"]:
                words = []    # its duration
                continue
            words.append(tok)
            if tok in _SCRIPT_FLAGS and len(words) > 1 and _INTERPRETER_RE.match(words[0].rsplit("/", 1)[-1]):
                cut = True
                break
    except ValueError:
        # An unclosed quote: its first line as written.
        return _cut((command or "").strip().splitlines()[0] if (command or "").strip() else "", _SHORT_COMMAND_MAX)
    if not words or words[0] in _SETUP_WORDS:
        return ""
    if words[0] in _COMPOUND_WORDS:
        cut = True
    if words[0].startswith("/"):
        words[0] = words[0].rsplit("/", 1)[-1]
    text = " ".join(shlex.quote(w) if w != shlex.quote(w) and " " in w else w for w in words)
    return _cut(text + (" …" if cut else ""), _SHORT_COMMAND_MAX)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _exec_commands(chat) -> dict:
    """{exec session id: {"command", "title"}} from the chat's exec tool cards:
    only the card has the call's title (ELI-232)."""
    out = {}
    for msg in _owui_branch(chat):
        output = msg.get("output") or []
        calls = {o.get("id"): o for o in output if o.get("type") == "function_call"}
        for o in output:
            if o.get("type") != "function_call_output":
                continue
            call = calls.get(o.get("call_id")) or {}
            if (call.get("name") or "").replace(TOOL_ERROR_MARK, "").strip() != "exec":
                continue
            m = _EXEC_SESSION_RE.search(_card_text(o))
            try:
                args = json.loads(call.get("arguments") or "{}")
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            command, title = args.get("command"), args.get("title")
            if m and isinstance(command, str) and command.strip():
                out[m.group(1)] = {"command": command.strip(),
                                   "title": title.strip() if isinstance(title, str) else ""}
    return out


def _belongs_to(task: dict, session_key: str) -> bool:
    """A task this chat started (its requester), or one run in it (an
    automation run's target session)."""
    return session_key in (task.get("sessionKey"), task.get("childSessionKey"), task.get("ownerKey"))


def _task_row(task: dict, commands: dict) -> dict:
    kind = task.get("kind") or ""
    title = (task.get("title") or "").strip()
    status = task.get("status")
    live = status in _LIVE_TASK_STATUSES
    if kind == "exec":
        return _command_row(task, commands.get(task.get("sourceId") or "") or {}, live)
    return {
        "id": task.get("id") or task.get("taskId"),
        "kind": _BACKGROUND_KINDS.get(kind, "Task"),
        "title": title or _BACKGROUND_KINDS.get(kind, "Task"),
        "status": status,
        "startedAt": task.get("startedAt") or task.get("createdAt"),
        "endedAt": None if live else (task.get("endedAt") or task.get("updatedAt")),
        # A running command's progress is always "Command running".
        "preview": (None if live and kind == "exec" else task.get("progressSummary") if live
                    else (task.get("error") or task.get("terminalSummary"))),
    }


def _signal_label(value) -> "str | None":
    """How a command's `exitSignal` reads: a name as the Gateway sent it (`SIGTERM`), a number (15) as its name,
    else "signal N". None when there is none (a number is what 2026-12-04's Background section choked on)."""
    if value in (None, "", 0):
        return None
    if isinstance(value, str):
        return value
    try:
        return signal.Signals(value).name
    except (ValueError, TypeError):
        return f"signal {value}"


def _command_row(task: dict, card: dict, live: bool) -> dict:
    """A background command row (ELI-232), titled by the agent's title, else
    its first real command."""
    command = card.get("command") or ""
    short = _short_command(command or (task.get("title") or "").strip())
    title = card.get("title") or short or "Shell command"
    if live:
        preview = short if card.get("title") and short != title else None
    else:
        code = task.get("exitCode")
        ended = _signal_label(task.get("exitSignal")) or (f"exit {code}" if code not in (None, 0) else None)
        said = _clean_line(task.get("error") or task.get("terminalSummary") or "")
        preview = " · ".join(p for p in (ended, said) if p) or None
    return {
        "id": task.get("id") or task.get("taskId"),
        "kind": _BACKGROUND_KINDS["exec"],
        "title": title,
        "status": task.get("status"),
        "startedAt": task.get("startedAt") or task.get("createdAt"),
        "endedAt": None if live else (task.get("endedAt") or task.get("updatedAt")),
        "preview": preview,
        "command": command or None,
    }


def _job_status(job: dict) -> str:
    state = job.get("state") or {}
    if state.get("runningAtMs"):
        return "running"
    last = state.get("lastRunStatus") or state.get("lastStatus")
    return {"ok": "completed", "error": "failed", "skipped": "skipped"}.get(last, "scheduled")


def _background_rows(tasks, agents, session_key: str, *, commands: dict) -> dict:
    """The Background section's data: only what belongs to this chat, whoever
    asks (ELI-175). None `tasks`: not readable. Automation runs are listed
    here; the automations themselves under Scheduled."""
    rows = []
    for t in tasks or []:
        if not _belongs_to(t, session_key) or (t.get("kind") or t.get("runtime")) not in _BACKGROUND_KINDS:
            continue
        rows.append(_task_row(t, commands))
    for a in agents or []:
        if a.get("state") != "launched":
            continue
        rows.append({
            "id": a["id"], "kind": "Agent", "title": a["title"],
            "status": "completed" if a.get("replyDone") else "running",
            "startedAt": a.get("startedAt"), "endedAt": None, "preview": None,
            "agent": a,
        })
    live = [r for r in rows if r["status"] in _LIVE_TASK_STATUSES]
    rest = sorted((r for r in rows if r["status"] not in _LIVE_TASK_STATUSES),
                  key=lambda r: r.get("startedAt") or 0, reverse=True)
    live.sort(key=lambda r: r.get("startedAt") or 0, reverse=True)
    return {
        "rows": live + rest[:_BACKGROUND_FINISHED_CAP],
        "total": len(rows),
        "tasksAvailable": tasks is not None,
    }


_TRAILING_UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", re.IGNORECASE)


def _control_ui_session_url(base: str, session_key: str) -> str | None:
    """The session's Control UI page (ELI-141): `<base>/chat/<agentId>/<hex>`
    of the key's trailing UUID (OpenClaw docs/web/urls.md). Else None."""
    base = (base or "").strip().rstrip("/")
    parts = (session_key or "").split(":", 2)
    if not base.lower().startswith(("http://", "https://")) or len(parts) != 3 or parts[0] != "agent":
        return None
    m = _TRAILING_UUID_RE.search(parts[2])
    if not m or not parts[1]:
        return None
    return f"{base}/chat/{parts[1]}/{m.group(1).lower().replace('-', '')}"


def _render_drawer_open_js(task: dict) -> str:
    return _DRAWER_OPEN_JS_TEMPLATE.replace("__OPENCLAW_TASK__", _json_for_js(task))


def _render_drawer_error_js(message: str, task_key: str | None = None) -> str:
    """`task_key`: only the drawer showing that sub-agent takes it."""
    return (_DRAWER_ERROR_JS_TEMPLATE.replace("__OPENCLAW_ERROR_MESSAGE__", _json_for_js(message))
            .replace("__OPENCLAW_TASK_KEY__", _json_for_js(task_key)))


def _render_drawer_fill_js(data: dict) -> str:
    return _DRAWER_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


# Bound on following sub-agent pushes, so a forgotten dialog cannot pin it.
_DIALOG_FOLLOW_MAX_S = 900
# Drawer refresh period. The page polls, so it stops with the drawer (ELI-155).
_SUBAGENT_POLL_INTERVAL_S = 2.5
# Background refresh period while a row runs: the Gateway pushes nothing when
# a background task ends (ELI-256).
_BACKGROUND_POLL_INTERVAL_S = 5


def _message_text_blocks(message: dict) -> list:
    content = message.get("content")
    if isinstance(content, str):
        return [content.strip()] if content.strip() else []
    return [b["text"].strip() for b in content or []
            if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip()]


def _spawn_message_text(message: dict) -> str | None:
    """A spawn message as the wrapped prompt, or None. From 2026.10.10
    `chat.history` shows the bare task and keeps the prompt in
    `__openclaw.modelPromptProjection.text` (ELI-164)."""
    if message.get("role") != "user":
        return None
    text = "\n".join(_message_text_blocks(message))
    if _is_spawn_message(text):
        return text
    meta = message.get("__openclaw") if isinstance(message.get("__openclaw"), dict) else {}
    projection = meta.get("modelPromptProjection") if isinstance(meta.get("modelPromptProjection"), dict) else {}
    prompt = projection.get("text")
    return prompt if _is_spawn_message(prompt) else None


def _spawn_task_of(messages: list) -> str | None:
    """The task from the child's spawn message, if the history still holds it."""
    for m in messages or []:
        wrapped = _spawn_message_text(m)
        if wrapped:
            return _subagent_task_text(wrapped)
    return None


# Wait for a /compact run: poll every _COMPACT_POLL_S seconds, give up after _COMPACT_DEADLINE_S
# (`openclaw sessions compact`'s own default RPC timeout).
_COMPACT_POLL_S = 1.5
# A compaction run is over at any of these row statuses: 2026.11.5 ends a stopped,
# timed-out or restart-cut run `killed`, `timeout` or `interrupted`; `cancelled`
# is an older Gateway's stop (ELI-512).
_COMPACT_ENDED_STATUSES = ("done", "failed", "cancelled", "killed", "timeout", "interrupted")
# A session row whose run is live, starting (`queued`) included.
_SESSION_LIVE_STATUSES = ("running", "queued")


def _session_row_live(row: dict) -> bool:
    """Whether a session row has a live run: 2026.11.5 reads `queued` while it starts one."""
    return row.get("hasActiveRun") is True or row.get("status") in _SESSION_LIVE_STATUSES
_COMPACT_DEADLINE_S = 180
_COMPACT_HISTORY_ROWS = 10
# The row can say "done" before the run's reply is in the history (2026.11.5 commits it after the run ends):
# wait this long for the reply before taking the run as compacted.
_COMPACT_REPLY_WAIT_S = 10


async def _compact_reply_in_history(conn, session_key: str, idempotency_key: str) -> str | None:
    """The compact run's own reply when it is in the session's history yet, else None
    (also when the read fails, so the caller polls again)."""
    try:
        history = await conn.send_request("chat.history", dict(sessionKey=session_key, limit=_COMPACT_HISTORY_ROWS),
                                          timeout=8)
    except Exception as ex:
        pipe_log(f"[status-action] compact reply read failed: {ex}")
        return None
    return _compact_reply((history or {}).get("messages"), idempotency_key)


# A /compact run always ends "done"; only its reply says whether it compacted.
_COMPACT_REFUSALS = ("Compaction failed", "Compaction unavailable")


def _compact_reply(messages: list, idempotency_key: str) -> str | None:
    """The compact run's own reply: the message with its idempotency key, else
    the first after the `/compact` turn."""
    def key_of(m):
        meta = m.get("__openclaw") if isinstance(m.get("__openclaw"), dict) else {}
        return m.get("idempotencyKey") or meta.get("idempotencyKey")

    after_ours = None
    for m in messages or []:
        if key_of(m) == f"{idempotency_key}:user":
            after_ours = True
        elif m.get("role") == "assistant" and (key_of(m) == idempotency_key or after_ours):
            return "\n".join(_message_text_blocks(m))
    return None


def _compact_refusal(reply: str | None) -> str | None:
    """The Gateway's reason when its reply says it did not compact, without
    the leading gear and the trailing context figures."""
    text = (reply or "").strip().removeprefix("⚙️").strip()
    head = text.split(" • ")[0].strip().rstrip(".")
    return head if head.startswith(_COMPACT_REFUSALS) else None


# The Gateway's largest history page (CHAT_HISTORY_MAX_ENTRIES), and byte
# budgets: the newest steps that fit, the rest behind "Show earlier steps".
_DRAWER_HISTORY_PAGE = 1000
_DRAWER_TEXT_MAX_CHARS = 50000
_DRAWER_RUN_BYTES = 512 * 1024
_DRAWER_RUN_BYTES_EARLIER = 4 * 1024 * 1024


async def _read_child_history(conn, child_key: str, budget: int, *, all_pages: bool) -> tuple[list, bool]:
    """The child's transcript, oldest first, and whether it is whole."""
    messages: list = []
    offset, size = 0, 0
    while True:
        params = dict(sessionKey=child_key, limit=_DRAWER_HISTORY_PAGE, maxChars=_DRAWER_TEXT_MAX_CHARS)
        if offset:
            params["offset"] = offset
        resp = await conn.send_request("chat.history", params, timeout=8) or {}
        page = resp.get("messages") or []
        messages = page + messages
        size += len(json.dumps(page))
        more = bool(resp.get("hasMore"))
        nxt = resp.get("nextOffset")
        if not (all_pages and more and page and size < budget and isinstance(nxt, int) and nxt > offset):
            return messages, not more
        offset = nxt


def _drawer_run_items(messages: list) -> list:
    """The child's run as the drawer's read-only chat, drawn as the chat's own
    rebuild draws it (`_history_renderer`)."""
    items: list = []
    stretch: list = []

    def flush():
        if not stretch:
            return
        out = _history_renderer(stretch).output
        results = {o.get("call_id"): _card_text(o) for o in out if o.get("type") == "function_call_output"}
        for o in out:
            if o.get("type") == "message":
                text = "".join(str(c.get("text") or "") for c in o.get("content") or [] if isinstance(c, dict)).strip()
                if text:
                    items.append({"kind": "text", "text": text})
            elif o.get("type") == "function_call":
                # A call item's own id is its call id; only its output carries `call_id`.
                items.append({"kind": "tool", "id": o.get("id"), "name": o.get("name") or "tool",
                              "args": o.get("arguments") or "", "result": results.get(o.get("id"))})
        stretch.clear()

    for m in messages or []:
        text = "\n".join(_message_text_blocks(m)) if m.get("role") == "user" else ""
        if not text:
            stretch.append(m)
            continue
        flush()
        if not _spawn_message_text(m):      # the task itself is the header's
            items.append({"kind": "user", "text": text})
    flush()
    return items


def _cap_run_items(items: list, budget: int) -> tuple[list, int]:
    """The newest items that fit `budget` bytes, and how many did not. The
    last item always stays, cut to its end."""
    sizes = [len(json.dumps(i)) for i in items]
    total, dropped = sum(sizes), 0
    while total > budget and dropped < len(items) - 1:
        total -= sizes[dropped]
        dropped += 1
    kept = items[dropped:]
    if total > budget and kept:
        last = dict(kept[-1])
        field = "result" if last.get("kind") == "tool" else "text"
        text = last.get(field) or ""
        room = max(0, len(text) - (total - budget) - 64)
        last[field] = "…" + text[len(text) - room:] if room else "…"
        kept = kept[:-1] + [last]
    return kept, dropped


_OWUI_SESSION_KEY_RE = re.compile(
    r"^agent:[^:]+:openwebui-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", re.IGNORECASE)


# An Open WebUI session's key on any agent: where a sub-agent's line of parents ends, a chat or a channel thread.
_OWUI_ROOT_KEY_RE = re.compile(r"agent:[^:]+:openwebui[-:]", re.IGNORECASE)
# The same, whole, for a chat: the user, then a saved chat or a temporary one, then the column's `-m<n>` if any.
_OWUI_CHAT_ROOT_KEY_RE = re.compile(
    rf"agent:[^:]+:openwebui-({_UUID_RE})-(?:{_UUID_RE}|(?:temporary|local):[^:]+(?::{_UUID_RE})?)(?:-m\d+)?",
    re.IGNORECASE)


async def _described_session(conn, key: str) -> dict:
    """The session's row, {} when the Gateway has none."""
    return ((await conn.send_request("sessions.describe", dict(key=key), timeout=8)) or {}).get("session") or {}


async def _own_session_row(conn, key: str, user_id) -> dict | None:
    """The session's row ({} when it is gone) when it is a chat of this user or descends from one, else None.
    The parents are the Gateway's own, or the child index's for a session it removed. Only the last one is judged
    by its key, which names the user the Pipe built it for. A failed read is None too."""
    if not isinstance(user_id, str) or not user_id:
        return None
    first, seen, at = None, set(), key
    try:
        while isinstance(at, str) and at and at.lower() not in seen:
            seen.add(at.lower())
            root = _OWUI_ROOT_KEY_RE.match(at)
            if root:
                chat = _OWUI_CHAT_ROOT_KEY_RE.fullmatch(at)
                if chat is None or chat.group(1).lower() != user_id.lower():
                    return None
                return first if first is not None else await _described_session(conn, at)
            row = await _described_session(conn, at)
            first = row if first is None else first
            at = (row.get("spawnedBy") or row.get("parentSessionKey") if row
                  else (_subagent_record(at) or {}).get("parent"))
    except Exception as ex:
        pipe_log(f"[status-action] subagent-detail: its parents could not be read: {ex}")
    return None


async def _drawer_parent(conn, session_row: dict, user_id) -> dict | None:
    """The header's "from" link: the Open WebUI chat or the parent sub-agent."""
    key = session_row.get("spawnedBy") or session_row.get("parentSessionKey")
    if not isinstance(key, str) or not key:
        return None
    m = _OWUI_SESSION_KEY_RE.match(key)
    if m:
        title = await _owui_chat_title(m.group(2), user_id) if user_id else None
        return {"title": title or "its chat", "chatId": m.group(2)}
    try:
        desc = await conn.send_request("sessions.describe", dict(key=key), timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] parent describe failed: {ex}")
        return None
    row = (desc or {}).get("session") or {}
    return {"title": (row.get("label") or row.get("displayName") or "").strip() or key, "childKey": key}


async def _previewed_task(conn, child_key: str, messages=None, whole=False) -> str | None:
    """The child's task from `sessions.preview`: 2026.10.5's `chat.history`
    shows the bare task with no spawn envelope to find it by. When the preview
    is the spawn preamble cut before its task (2026.12.15, ELI-441), the task is
    the first user message of a history read from its start."""
    try:
        resp = await conn.send_request("sessions.preview", dict(keys=[child_key], limit=20, maxChars=2000),
                                       timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] sessions.preview (drawer task) failed: {ex}")
        return None
    task = _subagent_task_texts(resp).get(child_key)
    if task is None and whole and child_key in _cut_spawn_keys(resp, {}):
        return _first_user_task(messages)
    return task


def _without_bare_task(items: list, task: str | None) -> list:
    """The items without a first user turn that repeats the header's task."""
    if task and items and items[0].get("kind") == "user" and items[0].get("text", "").strip() == task.strip():
        return items[1:]
    return items


async def _latest_preview(conn, child_key: str) -> str | None:
    """A running child's newest message as the list previews it: a claude-cli
    child's transcript is empty until it ends."""
    try:
        resp = await conn.send_request(
            "sessions.list", dict(search=child_key.rsplit(":", 1)[-1], limit=10, includeLastMessage=True), timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] latest preview failed: {ex}")
        return None
    row = next((r for r in (resp or {}).get("sessions") or [] if r.get("key") == child_key), {})
    preview = row.get("lastMessagePreview")
    return preview if isinstance(preview, str) and preview.strip() and not _is_spawn_message(preview) \
        and not _SUBAGENT_SPAWN_HEAD_RE.match(preview) else None


# The crab claw icon (ELI-231). A fixed gray stroke: Open WebUI draws it as an
# <img>, so currentColor never resolves, and inverts it 80% in dark mode.
ICON_URL = (
    "data:image/svg+xml;charset=utf-8,"
    "%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2024%2024'%20fill='none'%20"
    "stroke='%236b7280'%20stroke-width='1.6'%20stroke-linecap='round'%20stroke-linejoin='round'"
    "%3E%3Cpath%20d='M6.3%2014.6C4.6%2011.7%205.7%207.1%208.7%204.6C10.8%202.8%2013.4%202.3%2"
    "015.6%203.1C14.3%203.7%2013.4%204.4%2013%205.3L13.9%206.5L12%206.9C11.6%207.5%2011.3%208"
    ".1%2011.2%208.7C11.1%2011%2012.7%2012.9%2015.1%2012.7C16.4%2012.5%2017.3%2011.9%2017.8%2"
    "011.1L17.1%2010L18.6%209.7C18.6%209.2%2018.6%208.7%2018.5%208.2C20.5%2010.2%2020.6%2013."
    "4%2018.9%2015.8C17.1%2018.3%2014.2%2018.8%2011.6%2017.8C9.5%2017%207.5%2016.1%206.3%2014"
    ".6ZM7.8%2016L5.4%2019.6L9.1%2021.1L11%2017.6'/%3E%3C/svg%3E"
)


_STATUS_OPEN_MODE = "status"


class Action:
    class Valves(BaseModel):
        GATEWAY_URL: str = Field(
            default="localhost:18789",
            description="Copy this exactly from the Pipe's valves. Gateway as "
                        "host:port, e.g. 192.168.1.10:18789, or with a wss:// "
                        "prefix for a Gateway behind a TLS proxy. Used only "
                        "when this Action has to open its own connection "
                        "instead of reusing the Pipe's."
        )
        GATEWAY_TOKEN: str = Field(
            default="",
            description="Copy this exactly from the Pipe's valves. The value of "
                        "`gateway.auth.token` in your OpenClaw config. Used only "
                        "for the fallback connection."
        )
        DEVICE_IDENTITY: str = Field(
            default="",
            description="Copy this exactly from the Pipe's valves -- do not leave "
                        "it empty if the Pipe has one. It is what lets a fallback "
                        "connection be recognised as the same already-approved "
                        "device instead of raising a second pairing request."
        )
        STATE_DIR: str = Field(
            default="/data/openclaw-bridge",
            description="Copy this exactly from the Pipe's valves. It is how a "
                        "fallback connection finds the Pipe's persisted device "
                        "token on disk without re-pairing."
        )
        AGENT_ID: str = Field(
            default="main",
            description="Copy this exactly from the Pipe's valves -- the same "
                        "OpenClaw agent the Pipe routes chats to."
        )
        CONTROL_UI_URL: str = Field(
            default="",
            description="The address you open the OpenClaw Control UI at, e.g. "
                        "https://openclaw.example.com. When set, the Status "
                        "dialog and the sub-agent drawer link to the session in "
                        "it. Empty: no link."
        )

    def __init__(self):
        self.valves = self.Valves()
        self.icon_url = ICON_URL

    async def action(self, body: dict, __user__=None, __event_emitter__=None):
        """Dispatches on body["mode"]: absent or "status" (the toolbar click)
        opens the dialog; the other modes come from the dialog's own buttons.
        A mode-less click carrying `<!-- openclaw:taskId=... -->` (pre-ELI-100
        sub-agent messages) opens the sub-agent drawer instead."""
        mode = body.get("mode")
        if mode == CHAT_INFO_MODE:   # one per chat opened: no log line, no dialog
            return await self._chat_info(body, __user__)
        _log_request(mode or "status", body.get("dialogId"))
        if mode == "compact":
            return await self._run_compact(body, __user__, __event_emitter__)
        if mode == "subagent-detail":
            return await self._run_subagent_detail(body, __user__, __event_emitter__)
        if mode == "status-closed":
            # The page's dialog was dismissed: its open request stops following.
            dialog = _dialog_of(body, (__user__ or {}).get("id") or "unknown")
            if dialog:
                _open_dialogs.pop(body["dialogId"], None)
                dialog["closed"].set()
            return {"status": "ok"}
        if mode == THINKING_DEFAULT_MODE:
            return await self._save_thinking_default(body, __user__)
        if mode == "subagent-rows":
            return await self._run_subagent_rows(body, __user__, __event_emitter__)
        if mode == "background-rows":
            return await self._run_background_rows(body, __user__, __event_emitter__)
        if mode == _SCHEDULED_ROWS_MODE:
            return await self._run_scheduled_rows(body, __user__, __event_emitter__)
        if mode and mode != _STATUS_OPEN_MODE:
            return {"status": "error", "detail": "Unknown action. Reload the tab."}
        if mode is None:
            marker = _SUBAGENT_TASK_ID_MARKER_RE.search(body.get("content") or "")
            if marker:
                return await self._run_subagent_detail(
                    {**body, "taskId": marker.group(1)}, __user__, __event_emitter__,
                )
        try:
            return await self._run_status(body, __user__, __event_emitter__)
        finally:
            # Every status run redelivers the composer Status button, last so
            # it never delays the dialog. The Action is global, so only for
            # chats on the Pipe's model.
            model = body.get("model")
            ours = isinstance(model, str) and model.startswith(_COMPOSER_DEFAULT_MODEL_PREFIX)
            await _emit_composer_button(
                __event_emitter__,
                session_id=body.get("session_id"),
                chat_id=body.get("chat_id") if ours else None,
                chat_model=model if ours else None,
            )

    async def _chat_info(self, body: dict, __user__):
        """The composer script's lookup (ELI-628): the chat's model ids and the message the dialog targets, read here
        where the chat is, instead of the page downloading it whole. Only the user's own chat."""
        user_id = (__user__ or {}).get("id")
        chat_id = body.get("chat_id")
        chat = await _load_owui_chat(chat_id, user_id) if user_id and isinstance(chat_id, str) and chat_id else None
        if chat is None:
            return {"status": "error", "detail": "no such chat"}
        return _composer_chat_info(chat)

    async def _gateway_thinking(self, body: dict, __user__, describe=None) -> dict:
        """The chat's effective model and the thinking levels the Gateway advertises for it (ELI-652):
        `{"model", "levels", "state"}`. The model is the chat's own Pipe model, else the session's current one
        (sessions.describe); its levels are that model's `models.list` `thinkingLevels` ids, in the Gateway's
        order. `state`: THINKING_ADVERTISED, THINKING_EMPTY (the model offers none), THINKING_UNLISTED (the
        row has no such field, or the model is not known) or THINKING_UNAVAILABLE (the Gateway did not answer).
        `describe`: an awaitable of the dialog's own sessions.describe, so an open asks for it once.
        Read only: nothing is written."""
        user_id = (__user__ or {}).get("id")
        chat_id = body.get("chat_id")
        model_key = preset_model_key(await resolve_base_model(body.get("model")))
        try:
            conn, _source = await _get_action_connection(lambda: self.valves)
            session_key = (_owui_session_key(self.valves.AGENT_ID, user_id, chat_id)
                           if user_id and isinstance(chat_id, str) and chat_id else None)
            if model_key is None and session_key:
                try:
                    desc = await (describe if describe is not None else conn.send_request(
                        "sessions.describe", {"key": session_key}, timeout=_THINKING_READ_TIMEOUT_S))
                    model_key = _session_model_key((desc or {}).get("session"))
                except Exception as ex:
                    pipe_log(f"[status-action] thinking: no session model: {ex}")
            params = {"view": _THINKING_CATALOG_VIEW}
            if session_key:
                params = {"sessionKey": session_key, **params}
            catalog = await conn.send_request("models.list", params, timeout=_THINKING_READ_TIMEOUT_S)
        except Exception as ex:
            pipe_log(f"[status-action] thinking: could not read the Gateway's levels: {ex}")
            return {"model": model_key, "levels": [], "state": THINKING_UNAVAILABLE}
        row = _catalog_row((catalog or {}).get("models"), model_key) if model_key else None
        levels = _thinking_level_ids(row)
        if levels is None:
            return {"model": model_key, "levels": [], "state": THINKING_UNLISTED}
        return {"model": model_key, "levels": levels, "state": THINKING_ADVERTISED if levels else THINKING_EMPTY}

    async def _save_thinking_default(self, body: dict, __user__):
        """The dialog's Thinking level, saved in the user's own settings (thinking.py): UNSET (inherit), or a
        level the Gateway advertises for the chat's model right now, read again for this save."""
        level = body.get("level")
        if not isinstance(level, str) or not level:
            return {"status": "error", "detail": "not a thinking level"}
        user_id = (__user__ or {}).get("id")
        if not user_id:
            return {"status": "error", "detail": "no user"}
        if level != UNSET:
            offered = await self._gateway_thinking(body, __user__)
            if offered["state"] == THINKING_UNAVAILABLE:
                return {"status": "error",
                        "detail": "could not read this model's thinking levels from the Gateway, try again"}
            if level not in offered["levels"]:
                return {"status": "error", "detail": f"{offered['model'] or 'this model'} does not offer "
                                                     f"thinking level {level!r}"}
        try:
            await write_prefs(user_id, await resolve_function_id(body.get("model")), {THINKING_PREF: level})
        except Exception as ex:
            pipe_log(f"[status-action] could not save the thinking level: {ex}")
            return {"status": "error", "detail": "could not save it, try again"}
        return {"status": "ok", "level": level}

    async def _fill_thinking(self, body: dict, __user__, emit, describe=None) -> None:
        """The Thinking level section: inherit, then the levels the Gateway advertises for the chat's model,
        and the user's saved one, marked when the model does not offer it (it is kept, never converted)."""
        try:
            fid = await resolve_function_id(body.get("model"))
            current = await thinking_default_of(__user__ or {}, fid)
            offered = await self._gateway_thinking(body, __user__, describe)
            levels = [UNSET] + offered["levels"]
            await emit(_render_thinking_fill_js({
                **offered, "levels": levels, "current": current, "unsupported": current not in levels}))
        except Exception as ex:
            pipe_log(f"[status-action] thinking level failed: {ex}")
            await emit(_render_section_error_js("thinking", f"Could not read your thinking level: {ex}"))

    async def _run_status(self, body: dict, __user__, __event_emitter__, *, show_loading=True, notice=None):
        """Open the dialog with every section's title, then fill each section
        when its own data is in (ELI-163). All sources are requested at once;
        sub-agent transcripts wait for the section to open."""
        chat_id = body.get("chat_id")
        user_id = (__user__ or {}).get("id") or "unknown"

        if not chat_id:
            await __event_emitter__({
                "type": "notification",
                "data": {"type": "error", "content": "OpenClaw status: no chat_id on this message"},
            })
            return {"status": "error", "detail": "missing chat_id"}

        session_key = _owui_session_key(self.valves.AGENT_ID, user_id, chat_id)
        # A refresh after a compact replaces the open's reads.
        previous = _dialog_of(body, user_id)
        if previous:
            _open_dialogs.pop(body["dialogId"], None)
            previous["closed"].set()
        dialog_id, dialog = _dialog_open(user_id, session_key)

        emit = _dialog_emitter(__event_emitter__, dialog_id)

        async def emit_raw(code):
            await __event_emitter__({"type": "execute", "data": {"code": code}})

        if show_loading:
            identity = {
                "chatId": chat_id,
                "messageId": body.get("id"),
                "sessionId": body.get("session_id"),
                "owuiModel": body.get("model"),
                "dialogId": dialog_id,
                "pageId": body.get("page_id"),
                "openId": body.get("open_id"),
                "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, session_key),
                "subagentPollMs": int(_SUBAGENT_POLL_INTERVAL_S * 1000),
                "backgroundPollMs": int(_BACKGROUND_POLL_INTERVAL_S * 1000),
            }
            await emit_raw(_render_modal_open_js(identity))
        else:
            # Post-compact refresh: put the sections back first (named by the
            # dialog it replaces: the page still shows that one).
            await emit_raw(_for_dialog(
                _RESET_SECTIONS_JS.replace("__OPENCLAW_DIALOG_ID__", _json_for_js(dialog_id)),
                body.get("dialogId")))

        # The Thinking section names the session's model from this open's own describe, once it is asked for.
        describe_shared = _shared_describe_future()
        thinking_ready = asyncio.ensure_future(self._fill_thinking(body, __user__, emit, describe_shared))

        # Open WebUI only, so this section fills even with no Gateway.
        chat_task = asyncio.ensure_future(_load_owui_recent(chat_id, user_id))

        async def fill_agents():
            chat = await chat_task
            agents = _agent_call_rows(chat)
            await emit(_render_agents_fill_js({
                "agents": agents[:_SUBAGENT_LIST_CAP], "total": len(agents),
                "recent": _RECENT_MESSAGES if (chat or {}).get("truncated") else None,
                "fetchedAt": int(time.time() * 1000), "error": None,
            }))

        agents_ready = asyncio.ensure_future(fill_agents())

        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except asyncio.CancelledError:
            # The open was cancelled before its describe was asked for: the Thinking section must not wait on it.
            describe_shared.cancel()
            raise
        except Exception as ex:
            pipe_log(f"[status-action] connect failed: {ex}")
            describe_shared.set_exception(ex)
            for section in _GATEWAY_SECTIONS:
                await emit(_render_section_error_js(section, f"Could not connect: {ex}"))
            await asyncio.gather(agents_ready, thinking_ready, return_exceptions=True)
            return {"status": "error", "detail": str(ex)}

        # Followed while the chat runs (ELI-260); taken before the reads they guard.
        def chat_events():
            return [conn.session_change_event(session_key), conn.session_child_event(session_key)]
        watched = chat_events()

        # Every source at once; each section awaits only its own.
        desc_task = asyncio.ensure_future(
            conn.send_request("sessions.describe", dict(key=session_key), timeout=5))
        desc_task.add_done_callback(lambda task: _relay_outcome(task, describe_shared))
        usage_task = asyncio.ensure_future(conn.send_request("usage.status", {}, timeout=5))
        # `spawnedBy` gives current children (ELI-152), the child index the
        # rest. With each child's last message, as refills read it: the
        # transcript read differs, so the row would change in place (ELI-264).
        current_task = asyncio.ensure_future(conn.send_request(
            "sessions.list", dict(spawnedBy=session_key, limit=50, includeLastMessage=True), timeout=5))
        seed_task = None if _subagent_index_seeded() else asyncio.ensure_future(
            _list_all_sessions(conn))
        tasks_task = asyncio.ensure_future(_read_background_tasks(conn, session_key))
        jobs_task = asyncio.ensure_future(_read_scheduled(conn, session_key))

        def list_children():
            return conn.send_request(
                "sessions.list", dict(spawnedBy=session_key, limit=50, includeLastMessage=True), timeout=5,
            )

        async def fill_context(described=None):
            """Also returns provider/session_row for fill_limits."""
            try:
                desc = await (described or desc_task)
            except Exception as ex:
                pipe_log(f"[status-action] sessions.describe failed: {ex}")
                await emit(_render_context_fill_js({"error": f"Could not fetch context: {ex}"}))
                return None, {}

            session_row = (desc or {}).get("session") or {}
            provider = session_row.get("modelProvider") or "?"

            context_tokens = session_row.get("contextTokens")
            total_tokens = session_row.get("totalTokens")
            if context_tokens and total_tokens is None:
                # OpenClaw 2026.10.10 writes no totals after a session's first
                # run (ELI-223): use the newest call's own usage.
                try:
                    history = await conn.send_request(
                        "chat.history", dict(sessionKey=session_key, limit=20), timeout=5)
                    total_tokens = _history_latest_prompt_tokens(history)
                except Exception as ex:
                    pipe_log(f"[status-action] chat.history for the context failed: {ex}")
            context_data = None
            if context_tokens and total_tokens is not None:
                context_data = {
                    "usedTokens": _fmt_tokens(total_tokens),
                    "totalTokens": _fmt_tokens(context_tokens),
                    "pct": round(total_tokens / context_tokens * 100, 1),
                }

            goal_data = None
            goal = session_row.get("goal")
            if goal:
                goal_line = _format_goal_line(goal)
                if goal_line:
                    tokens_used = goal.get("tokensUsed")
                    budget = goal.get("tokenBudget")
                    goal_pct = (
                        round(tokens_used / budget * 100, 1)
                        if (tokens_used is not None and budget) else None
                    )
                    goal_data = {"line": goal_line, "pct": goal_pct}

            await emit(_render_context_fill_js({
                "provider": provider,
                "model": session_row.get("model") or "",
                "context": context_data,
                "goal": goal_data,
                "notice": notice,
                "source": source,
                "fetchedAt": int(time.time() * 1000),
                "error": None,
            }))
            return provider, session_row

        # The limits fill last shown: its "in progress" note follows the run (ELI-512).
        limits_shown: dict = {}

        async def fill_limits():
            provider, session_row = await context_ready
            if provider is None:
                await emit(_render_limits_fill_js(
                    {"error": "Could not tell which provider this chat uses (its context did not load)."}))
                return
            try:
                usage = await usage_task
            except Exception as ex:
                pipe_log(f"[status-action] usage.status failed: {ex}")
                await emit(_render_limits_fill_js({"error": f"Could not fetch rate limits: {ex}"}))
                return

            windows_data = _limits_windows_for(usage, provider)
            if not windows_data and provider == "anthropic":
                windows_data = await _claude_cli_usage_windows(conn)

            limits_shown.update({
                "provider": provider,
                "windows": windows_data,
                "entry": None if windows_data else _limits_entry_for(usage, provider),
                # A live run is when usage.status can report zero windows.
                "sessionActive": _session_row_live(session_row),
                "source": source,
                "fetchedAt": int(time.time() * 1000),
                "error": None,
            })
            await emit(_render_limits_fill_js(limits_shown))

        async def refill_limits_activity(session_row):
            """The limits note again once the run started or ended."""
            live = _session_row_live(session_row)
            if limits_shown and limits_shown["sessionActive"] != live:
                limits_shown["sessionActive"] = live
                await emit(_render_limits_fill_js(limits_shown))

        async def fill_background():
            await emit(_render_background_fill_js(
                await _background_data(tasks_task, chat_task, session_key, source)))

        async def fill_scheduled():
            await emit(_render_scheduled_fill_js(
                await _scheduled_data(conn, jobs_task, session_key, user_id, source)))

        children_seen, task_texts, latest = {}, {}, {}
        untitled: list = []
        # A claude-cli child's messages reach its transcript after its run
        # settles (ELI-262), so track who still owes them.
        ran, landed, finishing = set(), set(), []

        async def read_transcripts(keys, again=(), fresh=()):
            """Task and newest message of each child not read yet, or to read again."""
            unread = [k for k in keys if k not in task_texts or k in fresh
                      or (k in again and task_texts[k] is None)]
            if not unread:
                return
            try:
                previews = await conn.send_request(
                    "sessions.preview", dict(keys=unread, limit=20, maxChars=2000), timeout=5,
                )
            except Exception as ex:
                # Titles fall back to the spawn label; the rows still render.
                pipe_log(f"[status-action] sessions.preview (children) failed: {ex}")
                return
            texts, newest = _subagent_previews(previews)
            texts.update(await _cut_spawn_tasks(conn, previews, texts))
            task_texts.update({k: None for k in unread})
            task_texts.update(texts)
            latest.update({k: newest.get(k) for k in unread})

        async def read_children():
            """The current children plus each indexed child they lack. A failed
            list still shows the indexed ones."""
            known = _subagent_children(session_key)
            error = None
            try:
                current = [r for r in ((await current_task) or {}).get("sessions") or []
                           if _is_child_of(r, session_key)]
            except Exception as ex:
                error, current = ex, []
            rows = {r["key"]: r for r in current}
            stale = [k for k, snap in known.items() if k not in rows and not _subagent_final(snap)][:_SUBAGENT_LIST_CAP]
            looked = await asyncio.gather(*(_lookup_child(conn, k) for k in stale))
            found = [r for r in looked if r]
            # A recorded child no lookup finds is gone: its row comes from its
            # run (ELI-276). Not when the list itself failed.
            runs = _subagent_runs(session_key)
            gone = [] if error is not None else await asyncio.gather(*(
                _ended_child_row(conn, session_key, k, runs.get(k) or {})
                for k, r in zip(stale, looked) if not r))
            rows.update({r["key"]: r for r in [*found, *gone]})
            rows.update({k: snap for k, snap in known.items() if k not in rows and snap})
            if current or found or gone:
                _subagent_remember(session_key, rows=current + found + gone,
                                   runs={r["key"]: {"error": r["runError"]} for r in gone if r.get("runError")})
            if error is not None and not rows:
                raise error
            return {"sessions": list(rows.values())}

        async def seeded_children():
            """The seed's children of this chat the section lacks."""
            everything = (await seed_task) or {}
            _subagent_index_mark_seeded(everything.get("sessions") or [])
            return {"sessions": [snap for k, snap in _subagent_children(session_key).items()
                                 if snap and k not in children_seen]}

        def subagent_rows(shown):
            # Until the spawn message is in the transcript, the spawn call's
            # task titles it (ELI-178).
            spawned = _subagent_tasks(session_key)
            return [{**_subagent_row(r, task_texts.get(r["key"]) or spawned.get(r["key"]),
                                     latest.get(r["key"])),
                     "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, r["key"])}
                    for r in shown]

        async def fill_subagents(children, *, at_open=False):
            """Fill the Subagents section with every child (ELI-152), newest
            first, capped. A row carries what the drawer needs to paint its
            header at once. Returns the keys still running."""
            try:
                children_resp = await children
            except Exception as ex:
                pipe_log(f"[status-action] sessions.list (children) failed: {ex}")
                await emit(_render_subagents_fill_js({"error": f"Could not fetch subagents: {ex}"}))
                return []
            runs = _subagent_runs(session_key)
            for r in (children_resp or {}).get("sessions") or []:
                if _is_child_of(r, session_key):
                    run_error = (runs.get(r["key"]) or {}).get("error")
                    children_seen[r["key"]] = {**r, "runError": run_error} if run_error else r
            shown = sorted(children_seen.values(), key=_subagent_started, reverse=True)[:_SUBAGENT_LIST_CAP]
            running = [r["key"] for r in shown if _subagent_status(r.get("status")) in _LIVE_SUBAGENT_STATUSES]
            # Folded at the open, the section reads no transcripts until the
            # reader taps it (ELI-260/262, ELI-266).
            pending = ((at_open or dialog["pending"]) and not dialog["tapped"]
                       and not running and bool(shown))
            dialog["pending"] = pending
            # Read a running child's transcript again until its spawn message
            # titles it.
            spawned = _subagent_tasks(session_key)
            want = [r["key"] for r in shown if r["key"] in running and not (r.get("label") or "").strip()
                    and not spawned.get(r["key"])]
            waiting = [r["key"] for r in shown if r["key"] in ran and r["key"] not in landed
                       and _subagent_status(r.get("status")) == "completed"]
            if not pending:
                await read_transcripts([r["key"] for r in shown], again=want, fresh=waiting)
            untitled[:] = [k for k in want if not task_texts.get(k)]
            tasks = subagent_rows(shown)
            landed.update(t["id"] for t in tasks if t["id"] in waiting and t["terminalSummary"])
            finishing[:] = [k for k in waiting if k not in landed]
            ran.update(running)
            dialog["rows"], dialog["total"] = shown, len(children_seen)
            # Skip a refill that matches what the page has: it would undo a
            # failed tap's Retry or the tap's rows (ELI-268).
            sent = {"tasks": tasks, "total": len(children_seen), "pending": pending}
            if sent == dialog["subagents_sent"]:
                return running
            dialog["subagents_sent"] = sent
            await emit(_render_subagents_fill_js({
                **sent, "source": source, "fetchedAt": int(time.time() * 1000), "error": None,
            }))
            return running

        context_ready = asyncio.ensure_future(fill_context())
        limits_ready = asyncio.ensure_future(fill_limits())
        background_ready = asyncio.ensure_future(fill_background())
        subagents_ready = asyncio.ensure_future(fill_subagents(read_children(), at_open=True))
        scheduled_ready = asyncio.ensure_future(fill_scheduled())

        results = await asyncio.gather(context_ready, limits_ready, background_ready, subagents_ready,
                                       agents_ready, scheduled_ready, thinking_ready,
                                       return_exceptions=True)
        for name, result in zip(("context", "limits", "background", "subagents", "agents", "scheduled"), results):
            if isinstance(result, BaseException):
                pipe_log(f"[status-action] {name} section failed: {result!r}")
                await emit(_render_section_error_js(name, f"Could not load this section: {result}"))
        listed = results[3] if isinstance(results[3], list) else []

        pipe_log(f"[status-action] status dialog filled ({source})")

        if seed_task is not None:
            try:
                before = len(children_seen)
                more = await seeded_children()
                if more["sessions"] and not dialog["closed"].is_set():
                    seen_running = await fill_subagents(_resolved(more))
                    listed = seen_running if len(children_seen) > before else listed
            except Exception as ex:
                pipe_log(f"[status-action] child index seed failed: {ex}")

        # Hold the request open and refill on each pushed change to a listed
        # child (ELI-127), a title arriving (ELI-253) or a new child (ELI-260),
        # until none runs, the dialog closes or the bound passes. Each event is
        # taken before the read it guards.
        deadline = time.time() + _DIALOG_FOLLOW_MAX_S
        closed = dialog["closed"]
        subscribed = set()
        # Or the Pipe streams a reply whose chat.send has not started a run yet (ELI-260).
        running = _running_row(desc_task) or conn.has_reply(session_key)
        refill = bool(listed)   # their events are taken only below
        while not closed.is_set():
            appending = untitled + finishing
            for k in [k for k in appending if k not in subscribed]:
                subscribed.add(k)
                await conn.ensure_message_subscription(k)
            changes = watched + [conn.session_change_event(k) for k in listed]
            changes += [conn.session_message_event(k) for k in appending]
            if refill:
                following = listed
                listed = await fill_subagents(list_children())
                if set(listed) - set(following) or set(finishing) - set(appending):
                    continue    # a new child, or one to finish: take its event first
            if not listed and not running and not finishing:
                break
            waits = [asyncio.ensure_future(ev.wait()) for ev in changes]
            waits.append(asyncio.ensure_future(closed.wait()))
            try:
                done, _pending = await asyncio.wait(
                    waits, timeout=max(deadline - time.time(), 0), return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waits:
                    w.cancel()
            if not done or closed.is_set():
                break
            # Read the chat again: a dialog opened right after a send had no
            # context yet (ELI-262).
            watched = chat_events()
            described = asyncio.ensure_future(
                conn.send_request("sessions.describe", dict(key=session_key), timeout=5))
            await asyncio.wait([described])
            if described.exception() is None:
                _provider, session_row = await fill_context(described)
                await refill_limits_activity(session_row)
            else:
                pipe_log(f"[status-action] sessions.describe (follow) failed: {described.exception()}")
            running = _running_row(described) or conn.has_reply(session_key)
            refill = True
        return {"status": "ok"}

    async def _run_subagent_rows(self, body: dict, __user__, __event_emitter__):
        """A folded Subagents section opened (ELI-163): read the open's listed
        children's transcripts and refill."""
        user_id = (__user__ or {}).get("id") or "unknown"
        dialog = _dialog_of(body, user_id)

        emit = _dialog_emitter(__event_emitter__, body.get("dialogId"))

        if dialog is None:
            await emit(_render_subagents_fill_js({"error": "This dialog is out of date: open it again."}))
            return {"status": "error", "detail": "unknown dialog"}
        dialog["tapped"] = True
        rows = dialog["rows"]
        try:
            conn, source = await _get_action_connection(lambda: self.valves)
            previews = await conn.send_request(
                "sessions.preview", dict(keys=[r["key"] for r in rows], limit=20, maxChars=2000), timeout=5)
        except Exception as ex:
            pipe_log(f"[status-action] sessions.preview (fold) failed: {ex}")
            previews, source = None, "action-own"
        texts, newest = _subagent_previews(previews)
        if previews is not None:
            texts.update(await _cut_spawn_tasks(conn, previews, texts))
        spawned = _subagent_tasks(dialog["session"])
        sent = {"tasks": [{**_subagent_row(r, texts.get(r["key"]) or spawned.get(r["key"]), newest.get(r["key"])),
                           "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, r["key"])}
                          for r in rows],
                "total": dialog["total"], "pending": False}
        dialog["subagents_sent"] = sent
        await emit(_render_subagents_fill_js({
            **sent, "source": source, "fetchedAt": int(time.time() * 1000), "error": None,
        }))
        return {"status": "ok"}

    async def _run_background_rows(self, body: dict, __user__, __event_emitter__):
        """The Background section again (ELI-256): the page polls while a row
        runs, since the Gateway pushes nothing when a task ends."""
        chat_id = body.get("chat_id")
        user_id = (__user__ or {}).get("id") or "unknown"

        emit = _dialog_emitter(__event_emitter__, body.get("dialogId"))

        if not chat_id:
            return {"status": "error", "detail": "missing chat_id"}
        session_key = _owui_session_key(self.valves.AGENT_ID, user_id, chat_id)
        chat_task = asyncio.ensure_future(_load_owui_recent(chat_id, user_id))
        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except Exception as ex:
            # The page keeps its rows and asks again (ELI-261).
            pipe_log(f"[status-action] background-rows connect failed: {ex}")
            chat_task.cancel()
            return {"status": "error", "detail": str(ex)}
        data = await _background_data(
            asyncio.ensure_future(_read_background_tasks(conn, session_key)), chat_task, session_key, source)
        # A failed refill keeps the rows shown (ELI-261).
        await emit(_render_background_fill_js({**data, "refill": True}))
        return {"status": "ok"}

    async def _run_scheduled_rows(self, body: dict, __user__, __event_emitter__):
        """The Scheduled section's follow: the page asks once per fill; this
        waits for the Gateway's `cron` event past the revision the page shows
        (or a socket gap), then reads and fills again. No timer: nothing is
        read until something changed. It ends without a fill when the dialog
        closes or its follow bound passes, and the page then stops asking."""
        user_id = (__user__ or {}).get("id") or "unknown"
        dialog = _dialog_of(body, user_id)

        emit = _dialog_emitter(__event_emitter__, body.get("dialogId"))

        if dialog is None:
            # Another worker's dialog, or one this worker forgot: say so.
            await emit(_render_section_error_js("scheduled", "This dialog is out of date: open it again."))
            return {"status": "error", "detail": "unknown dialog"}
        session_key = dialog["session"]
        # One follow per dialog: a newer ask (a second page showing the same
        # dialog, a retry) ends this one without a fill, so parked asks never
        # pile up, and fills cannot multiply with the pages (ELI-600).
        if dialog["sched_stop"] is not None:
            dialog["sched_stop"].set()
        superseded = dialog["sched_stop"] = asyncio.Event()

        def ended() -> bool:
            return dialog["closed"].is_set() or superseded.is_set() or time.time() >= dialog["expires"]

        # Every wait here is on an event: a `cron` event, the connection's
        # reconnect (hello) or close, the dialog's close, or its follow bound.
        waited = False
        stale = False
        while True:
            if ended():
                return {"status": "ok"}
            known = _known_action_connection()
            back = known.cron_event() if known is not None else None
            try:
                conn, source = await _get_action_connection(lambda: self.valves)
            except Exception as ex:
                pipe_log(f"[status-action] scheduled-rows connect failed: {ex}")
                if back is None:
                    return {"status": "error", "detail": str(ex)}
                if not stale:
                    stale = True
                    await emit(_render_scheduled_stale_js())
                if not await _changed_or_ended(back, dialog, superseded):
                    return {"status": "ok"}
                continue
            # Compared and taken with no await between: a change after it sets the event.
            if not waited and not stale and body.get("revision") == _cron_token(conn):
                waited = True
                if not await _changed_or_ended(conn.cron_event(), dialog, superseded):
                    return {"status": "ok"}
                continue        # read through a live connection: this one may have closed
            break
        data = await _scheduled_data(conn, asyncio.ensure_future(_read_scheduled(conn, session_key)),
                                     session_key, user_id, source)
        if ended():
            return {"status": "ok"}
        await emit(_render_scheduled_fill_js(data))
        return {"status": "ok"}

    async def _run_compact(self, body: dict, __user__, __event_emitter__):
        """Send /compact and poll until done, then refresh the dialog.

        chat.send, not sessions.compact: that RPC rejects webchat-classified
        connections (rejectWebchatSessionMutation), as the Pipe's is. The
        "/compact" text so becomes a turn in the stored transcript, accepted.
        """
        chat_id = body.get("chat_id")
        user_id = (__user__ or {}).get("id") or "unknown"

        if not chat_id:
            await __event_emitter__({
                "type": "execute",
                "data": {"code": _render_sections_error_js("Missing chat_id")},
            })
            return {"status": "error", "detail": "missing chat_id"}

        session_key = _owui_session_key(self.valves.AGENT_ID, user_id, chat_id)

        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except Exception as ex:
            await __event_emitter__({
                "type": "execute",
                "data": {"code": _render_sections_error_js(f"Could not connect: {ex}")},
            })
            return {"status": "error", "detail": str(ex)}

        if conn.active_run_id_for_session(session_key):
            await __event_emitter__({
                "type": "execute",
                "data": {"code": _render_sections_error_js(
                    "A response is currently in progress -- wait for it to "
                    "finish before compacting."
                )},
            })
            return {"status": "error", "detail": "session busy"}

        # Only the page showing the dialog Compact was pressed in: another
        # page's dialog of the same chat is not reset, so it must not be cleared.
        await __event_emitter__({"type": "execute", "data": {
            "code": _for_dialog(_MODAL_COMPACTING_JS, body.get("dialogId"))}})

        idempotency_key = f"{ACTION_RUN_PREFIX}compact-{chat_id}-{time.time()}"
        try:
            compact_params = _owui_chat_send_params(
                session_key=session_key,
                message="/compact",
                # ACTION_RUN_PREFIX: the turn path never gives this run a message.
                idempotency_key=idempotency_key,
                owui_chat_id=chat_id,
                owui_user_id=user_id,
            )
            # Never deliver this run to other channels (as send_stop does).
            compact_params["deliver"] = False
            send_resp = await _run_request(conn, RUN_SEND, compact_params, timeout=30)
        except Exception as ex:
            pipe_log(f"[status-action] compact chat.send failed: {ex}")
            await __event_emitter__({
                "type": "execute",
                "data": {"code": _render_sections_error_js(f"Could not start compact: {ex}")},
            })
            return {"status": "error", "detail": str(ex)}

        pipe_log(f"[status-action] compact started, runId={send_resp.get('runId')}")

        deadline = time.time() + _COMPACT_DEADLINE_S
        status = None
        observed_reply = None
        while time.time() < deadline:
            await asyncio.sleep(_COMPACT_POLL_S)
            try:
                desc = await conn.send_request("sessions.describe", dict(key=session_key), timeout=8)
            except Exception as ex:
                pipe_log(f"[status-action] compact poll failed: {ex}")
                continue
            row = (desc or {}).get("session") or {}
            status = row.get("status")
            if status in _COMPACT_ENDED_STATUSES:
                break
            # From 2026.11.5 a compaction clears the row's run fields, so its status never says "done":
            # the run is over when its own reply is in the history and no run is active.
            if not status and row.get("hasActiveRun") is False:
                observed_reply = await _compact_reply_in_history(conn, session_key, idempotency_key)
                if observed_reply is not None:
                    status = "done"
                    break

        if status not in _COMPACT_ENDED_STATUSES:
            await __event_emitter__({
                "type": "execute",
                "data": {"code": _render_sections_error_js(
                    "Compact timed out -- it may still finish in the background."
                )},
            })
            return {"status": "error", "detail": "timeout"}

        if status != "done":
            await __event_emitter__({
                "type": "execute",
                "data": {"code": _render_sections_error_js(f"Compact {status}.")},
            })
            return {"status": "error", "detail": status}

        # The run is done either way; its reply says whether it compacted (ELI-209).
        # The reply that ended the poll is the one classified: a second read could fail and drop the notice.
        reply = observed_reply
        reply_deadline = time.time() + _COMPACT_REPLY_WAIT_S
        while reply is None:
            reply = await _compact_reply_in_history(conn, session_key, idempotency_key)
            if reply is None and time.time() < reply_deadline:
                await asyncio.sleep(_COMPACT_POLL_S)
            elif reply is None:
                break
        refusal = _compact_refusal(reply)
        if refusal:
            pipe_log(f"[status-action] compact refused: {refusal}")
            await self._run_status(body, __user__, __event_emitter__, show_loading=False, notice=refusal)
            return {"status": "error", "detail": refusal}

        pipe_log("[status-action] compact done, refreshing status")
        return await self._run_status(body, __user__, __event_emitter__, show_loading=False)

    async def _run_subagent_detail(self, body: dict, __user__, __event_emitter__):
        """Fill the sub-agent drawer once. The page polls every
        _SUBAGENT_POLL_INTERVAL_S while it runs, so nothing outlives a closed
        drawer (ELI-155). Without `opened`, the drawer is opened from here."""
        task_id = body.get("taskId")
        if not task_id or not isinstance(task_id, str):
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js("Missing taskId")
            }})
            return {"status": "error", "detail": "missing taskId"}

        if not body.get("opened"):
            await __event_emitter__({"type": "execute", "data": {"code": _render_drawer_open_js({
                "id": task_id, "childSessionKey": task_id, "title": body.get("taskTitle"),
                "status": body.get("taskStatus"),
                "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, task_id),
            })}})

        if not task_id.startswith("agent:"):
            # A pre-ELI-100 Tasks API id; only the removed tasks.get resolved it.
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js("This sub-agent's details are no longer available.")
            }})
            return {"status": "error", "detail": "legacy task id"}

        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except Exception as ex:
            pipe_log(f"[status-action] subagent-detail connect failed: {ex}")
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js(f"Could not connect: {ex}", task_id)
            }})
            return {"status": "error", "detail": str(ex)}

        user_id = (__user__ or {}).get("id") if isinstance(__user__, dict) else None
        session_row = await _own_session_row(conn, task_id, user_id)
        if session_row is None:
            return await self._subagent_not_found(task_id, __event_emitter__)
        return await self._fill_subagent_detail(
            conn, source, task_id, session_row, __event_emitter__,
            # The header's "from" link is read once, with the drawer's first fill.
            parent_for=user_id if (body.get("first") or not body.get("opened")) else False,
            earlier=bool(body.get("earlier")),
        )

    async def _subagent_not_found(self, child_key, __event_emitter__):
        """The one answer for a session that does not exist and for one that is not under the caller's chats."""
        await __event_emitter__({"type": "execute", "data": {
            "code": _render_drawer_error_js("Sub-agent not found.", child_key)
        }})
        return {"status": "error", "detail": "sub-agent not found"}

    async def _fill_subagent_detail(self, conn, source, child_key, session_row, __event_emitter__, *,
                                    parent_for=False, earlier=False):
        """Push one read of the child session's run to the drawer.
        `session_row`: its row as `_own_session_row` read it, {} when it is gone.
        `parent_for`: the user to read the parent chat as, or False to skip.
        `earlier`: include the steps a normal read leaves out."""
        budget = _DRAWER_RUN_BYTES_EARLIER if earlier else _DRAWER_RUN_BYTES
        try:
            messages, whole = await _read_child_history(conn, child_key, budget, all_pages=earlier)
        except Exception as ex:
            pipe_log(f"[status-action] subagent detail fetch failed: {ex}")
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js(f"Could not fetch sub-agent: {ex}", child_key)
            }})
            return {"status": "error", "detail": str(ex)}

        record = _subagent_record(child_key)
        gone = not session_row and record is not None
        if gone:
            # Removed when it ended (cleanup "delete"): the child index is all
            # there is (ELI-276).
            session_row = {"spawnedBy": record["parent"], "gone": True, **(record["row"] or {})}
        if not session_row:
            return await self._subagent_not_found(child_key, __event_emitter__)
        if record and record["run"].get("error"):
            session_row = {**session_row, "runError": record["run"]["error"]}

        parent = session_row.get("spawnedBy") or session_row.get("parentSessionKey")
        task_text = _spawn_task_of(messages) or _subagent_tasks(parent).get(child_key)
        if task_text is None:
            task_text = await _previewed_task(conn, child_key, messages, whole)
        task = _subagent_row({"key": child_key, **session_row}, task_text)
        items, dropped = _cap_run_items(_without_bare_task(_drawer_run_items(messages), task_text), budget)
        claude_cli = (session_row.get("agentRuntime") or {}).get("id") == "claude-cli"
        note = latest = None
        if claude_cli and task["status"] in _LIVE_SUBAGENT_STATUSES:
            # A claude-cli run reaches its transcript only when it ends
            # (Gateway 2026.9.3); until then the list preview is its newest line.
            note, latest = "cli-running", await _latest_preview(conn, child_key)
        elif claude_cli and task["status"] == "cancelled":
            note = "cli-stopped"   # stopped before it ended: nothing of it was saved
        note_text = None
        if gone:
            note, note_text = "gone", ("Its session was removed when it ended (spawned with cleanup"
                                       " \"delete\"), so its run is no longer kept.")
        parent = await _drawer_parent(conn, session_row, parent_for) if parent_for is not False else None

        await __event_emitter__({"type": "execute", "data": {"code": _render_drawer_fill_js({
            "childSessionKey": child_key,
            "task": {**{k: task[k] for k in ("title", "status", "startedAt", "endedAt", "task", "error")},
                     "model": session_row.get("model")},
            "parent": parent,
            "items": items,
            "earlier": {"count": dropped, "more": not whole} if dropped or not whole else None,
            "note": note, "noteText": note_text, "latest": latest,
            "source": source, "fetchedAt": int(time.time() * 1000), "error": None,
        })}})
        return {"status": "ok"}
