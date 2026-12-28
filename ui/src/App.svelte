<script module lang="ts">
  // Only the keys, not the unmounted sessions. Host navigation may have
  // pushed a new chat above a still-loading frame before we can pop it.
  const closed = new Map<string, { url: string; detail?: string }>();
  function skipClosed(event: PopStateEvent) {
    const key = event.state?.clawRoot;
    const layer = closed.get(key);
    if (!layer || layer.url !== location.href) return;
    closed.delete(key);
    if (!closed.size) window.removeEventListener("popstate", skipClosed);
    history.go(
      layer.detail && event.state.clawDetail === layer.detail ? -2 : -1,
    );
  }
  function rememberClosed(key: string, url: string, detail?: string) {
    closed.set(key, { url, detail });
    window.addEventListener("popstate", skipClosed);
  }
</script>

<script lang="ts">
  import CodeBlock from "./CodeBlock.svelte";
  import { MediaQuery } from "svelte/reactivity";
  import { tick, onMount, onDestroy } from "svelte";
  import { t, locale } from "./locale";
  import { uid } from "./adapter.svelte";
  import Collapsible from "./Collapsible.svelte";
  import Layer from "./Layer.svelte";
  import { phoneQuery } from "./viewport";
  import type { Session, Task } from "./adapter.svelte";
  let {
    session: s,
    closeDialog,
    beforeRewind,
    onRemoved,
  }: { session: Session; closeDialog: () => void; beforeRewind: () => void; onRemoved?: () => void } = $props();
  onDestroy(() => onRemoved?.());
  const phone = new MediaQuery(phoneQuery);
  const hover = new MediaQuery("(hover: hover)");
  const groups = {
    background: t("background"),
    scheduled: t("scheduled"),
    subagents: t("subagents"),
    agents: t("agents"),
  };
  type Group = keyof typeof groups;
  const empty = {
    background: t("bg_empty"),
    scheduled: t("scheduled_empty"),
    subagents: t("children_empty"),
    agents: t("agents_empty"),
  };
  const keys = Object.keys(groups) as Group[];
  const active = (row: Task) =>
    ["running", "queued"].includes(row.status ?? row.state ?? "");
  function statusLabel(value = "") {
    return [
      "running",
      "queued",
      "failed",
      "completed",
      "scheduled",
      "stopped",
      "launched",
      "returned",
      "done",
      "cancelled",
      "timed_out",
      "ended",
      "skipped",
      "cut off",
    ].includes(value)
      ? t("state_" + value.replace(" ", "_"))
      : value;
  }
  function bgLine(row: Task) {
    let info = row.error || row.preview;
    if (row.job && row.status === "failed" && (row.failedInARow ?? 0) > 1)
      info =
        t("failure_count")
          .replace("{n}", String(row.failedInARow))
          .toLowerCase() +
        ": " +
        (row.error || "");
    else if (row.job && row.nextRunAtMs && !active(row) && !row.error)
      info = t("next") + new Date(row.nextRunAtMs).toLocaleString();
    const kind =
      row.kind === "Automation"
        ? t("automation")
        : row.kind === "Command"
          ? t("command")
          : row.kind;
    return [kind, info].filter(Boolean).join(" · ");
  }
  const warn = 60,
    critical = 85,
    full = 100,
    second = 1000;
  let expanded = $state<Partial<Record<Group, boolean>>>({});
  // Match stock collapsible(): choose a default on first fill only.
  // Completing a child must not remove the row under a pending tap.
  $effect(() => {
    for (const { key, source, shown } of sections) {
      if (source && expanded[key] === undefined)
        expanded[key] = shown;
    }
  });
  let sections = $derived(
    keys.map((key) => {
      const source = s.sections[key];
      const rows = source?.rows ?? source?.tasks ?? source?.agents ?? [];
      const autoOpen = rows.some(active) && !(key === "subagents" && source?.allThreaded);
      return { key, source, rows, shown: expanded[key] ?? autoOpen };
    }),
  );
  let trigger: HTMLElement | undefined;
  let more = $state(false);
  let visibleHeight = $state(0);
  let contentHeight = $state(0);
  let now = $state(Date.now());
  let saving = $state(false);
  let saved = $state("");
  let savedFor: typeof thinking = $state();
  let requested: typeof s.sections.subagents;
  $effect(() => {
    const source = s.sections.subagents;
    if (!expanded.subagents) {
      if (rowError) requested = undefined;
    }
    else if (source?.pending && requested !== source) {
      requested = source;
      void loadRows();
    }
  });
  let rowError = $state("");
  async function loadRows() {
    const source = s.sections.subagents;
    rowError = "";
    try {
      await s.ask("subagent-rows");
      if (source?.pending && source === s.sections.subagents)
        rowError = t("waiting");
    } catch (error) {
      if (source === s.sections.subagents) {
        const http =
          error instanceof Error &&
          error.message.match(/Action failed: (\d{3})$/);
        rowError =
          t("children_error") +
          " " +
          (http ? "HTTP " + http[1] : t("fetch_failed"));
      }
    }
  }
  const minute = 60;
  function duration(start: number | string, end: number | string) {
    const toMs = (value: number | string) =>
      typeof value === "string" ? Date.parse(value) : value;
    const seconds = Math.max(0, Math.floor((toMs(end) - toMs(start)) / second));
    const minutes = Math.floor(seconds / minute);
    const hours = Math.floor(minutes / minute);
    const day = 24;
    const pad = (n: number) => String(n).padStart(2, "0");
    if (hours >= day)
      return Math.floor(hours / day) + "d" + pad(hours % day) + "h";
    if (hours) return hours + "h" + pad(minutes % minute) + "m";
    return minutes ? minutes + "m" : seconds + "s";
  }

  let context = $derived(s.sections.context);
  let thinking = $derived(s.sections.thinking);
  const modelName = $derived(thinking?.model || t("chat_model"));
  const known = $derived(
    thinking?.state === "advertised" || thinking?.state === "empty",
  );
  const sourceNote = $derived(
    thinking?.state &&
      ["advertised", "empty", "unknown", "unavailable"].includes(thinking.state)
      ? t("ladder_" + thinking.state).replace("{model}", modelName)
      : "",
  );
  let limits = $derived(s.sections.limits);
  const billingEntry = $derived(
    !limits?.windows?.length ? limits?.entry : undefined,
  );
  const billingTitle = $derived(
    [
      ...new Set(
        [billingEntry?.name, billingEntry?.plan, billingEntry?.summary].filter(
          Boolean,
        ),
      ),
    ].join(" · "),
  );
  const retained = $derived(
    thinking?.unsupported ? thinking.current : thinking?.retained,
  );
  let task = $derived(s.detail?.task ?? s.selected);
  let localAgent = $derived(!task?.childSessionKey && !!task?.state);
  const clockTime = (date: number) =>
    new Date(date).toLocaleTimeString("en-GB");
  onMount(() => {
    const clock = setInterval(() => (now = Date.now()), second);
    const openedAt = location.href;
    const rootEntry =
      (s.retry || s.identity.messageId || s.identity.initialTask) && phone.current
        ? uid()
        : undefined;
    if (rootEntry)
      history.pushState(
        { ...history.state, clawRoot: rootEntry, clawUrl: openedAt },
        "",
      );
    if (s.identity.initialTask) inspect(s.identity.initialTask);
    function rootBack() {
      if (rootEntry && history.state?.clawRoot !== rootEntry) closeDialog();
    }
    window.addEventListener("popstate", rootBack);
    window.addEventListener("popstate", onHistory);
    return () => {
      clearInterval(clock);
      window.removeEventListener("popstate", rootBack);
      window.removeEventListener("popstate", onHistory);
      if (!rootEntry) return releaseEntry(true);
      // Never rewind a router navigation. If the router already pushed
      // another chat, skip our stranded layers when Back reaches them.
      const depth = entry && history.state?.clawDetail === entry ? 2 : 1;
      if (
        !handedOff &&
        history.state?.clawRoot === rootEntry &&
        location.href === openedAt
      ) {
        beforeRewind();
        history.go(-depth);
      } else {
        rememberClosed(rootEntry, openedAt, entry);
      }
    };
  });
  function request(mode: string, opts: Record<string, unknown> = {}) {
    return s.ask(mode, opts).catch((e) => {
      if (!s.busy) s.message = String(e);
    });
  }
  async function compact() {
    const dialog = s.identity.dialogId;
    s.message = "";
    s.busy = true;
    try {
      const result = await s.ask("compact");
      // A socket refresh replaces the dialog ID. Do not overwrite its
      // authoritative refusal notice with a late HTTP response.
      if (dialog !== s.identity.dialogId || !s.busy) return;
      if (result.status === "error") {
        s.fail(
          result.detail === "timeout"
            ? "Compact timed out. It may still finish in the background."
            : result.detail || "Compact failed.",
        );
      } else {
        s.busy = false;
        await request("status");
      }
    } catch (error) {
      if (dialog === s.identity.dialogId && s.busy) s.fail(error);
    }
  }
  async function save(el: HTMLSelectElement) {
    const level = el.value;
    const original = thinking;
    savedFor = original;
    saving = true;
    try {
      const res = await s.ask("thinking-default", { level });
      if (res.status !== "ok") throw Error(res.detail || t("not_saved"));
      // Compact rotates the dialog ID, not this session. A successful
      // preference write also wins if the new catalog has not arrived yet.
      s.savedLevel = level;
      saved =
        t("saved") + (level === original?.unset ? t("model") : level) + ".";
      if (thinking) {
        savedFor = thinking;
        if (thinking.unsupported) thinking.retained = thinking.current;
        else if (original?.unsupported) thinking.retained = original.current;
        thinking.current = level;
        thinking.unsupported = !thinking.levels?.includes(level);
      }
    } catch (e) {
      savedFor = thinking;
      saved = t("save_error") + (e instanceof Error ? e.message : String(e));
      el.value = thinking?.current ?? "";
    } finally {
      saving = false;
    }
  }
  let expandedChild: Task | undefined;
  let initialFailure = $state(false);
  async function read(earlier = false) {
    const t = s.selected;
    if (earlier) expandedChild = t;
    if (t?.childSessionKey) {
      const detailRequest = uid();
      s.detailRequest = detailRequest;
      try {
        await s.ask("subagent-detail", {
          detailRequest,
          opened: true,
          first: !s.detail,
          taskId: t.childSessionKey,
          earlier: expandedChild === t,
        });
      } catch (error) {
        if (s.detailRequest !== detailRequest) return;
        if (!s.detail) initialFailure = true;
        else if (!s.busy) s.message = String(error);
      }
    }
  }
  // One mobile history entry per detail layer, not per parent hop.
  // Never traverse a history entry owned by the host router.
  let entry: string | undefined;
  let handedOff = false;
  function followChat(event: MouseEvent) {
    // OWUI may still be loading the destination when it unmounts Status.
    // Never rewind a same-tab navigation already handed to the router.
    if (
      event.button === 0 &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.shiftKey &&
      !event.altKey &&
      !event.defaultPrevented
    )
      handedOff = true;
  }
  function releaseEntry(closing = false) {
    const owned = entry && history.state?.clawDetail === entry;
    entry = undefined;
    if (owned && !handedOff) {
      if (closing) beforeRewind();
      history.back();
    }
    handedOff = false;
  }
  function onHistory() {
    if (entry && history.state?.clawDetail !== entry) {
      entry = undefined;
      if (s.selected) void back();
    }
  }
  function inspect(row: Task, el?: HTMLElement) {
    if (phone.current && !entry) {
      handedOff = false;
      entry = uid();
      history.pushState({ ...history.state, clawDetail: entry }, "");
    }
    trigger = el;
    openTask(row);
  }
  let scroller = $state<HTMLDivElement>();
  let followed: string | undefined;
  $effect.pre(() => {
    const body = scroller;
    const data = s.detail;
    if (!data || !body) {
      followed = undefined;
      return;
    }
    const followEnd =
      followed !== data.childSessionKey ||
      body.scrollHeight - body.clientHeight - body.scrollTop < 32;
    followed = data.childSessionKey;
    if (followEnd)
      void tick().then(() => {
        if (body.isConnected) body.scrollTop = body.scrollHeight;
      });
  });
  const parent = $derived(s.detail?.parent);
  function openParent() {
    const key = parent?.childKey;
    if (key) openTask({ id: key, childSessionKey: key, title: parent.title });
  }
  function openTask(row: Task) {
    expandedChild = undefined;
    initialFailure = false;
    s.detail = undefined;
    s.selected = row.agent ?? row;
    more = false;
    void read();
  }
  async function back() {
    releaseEntry();
    s.detailRequest = undefined;
    expandedChild = undefined;
    s.selected = undefined;
    s.detail = undefined;
    await tick();
    trigger?.focus({ preventScroll: true });
  }
  // Each fill replaces this effect. Retry only if no fill took ownership.
  function follow(delay: number, ask: () => Promise<unknown>) {
    let stopped = false;
    async function poll() {
      await ask();
      if (!stopped) timer = setTimeout(poll, delay);
    }
    let timer = setTimeout(poll, delay);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }
  $effect(() => {
    const child = s.selected;
    if (!child?.childSessionKey || !active(s.detail?.task ?? child)) return;
    return follow(s.identity.subagentPollMs, () => read());
  });
  $effect(() => {
    const bg = s.sections.background;
    if (!bg?.retryRead && !bg?.errors?.length && !bg?.rows?.some(active))
      return;
    return follow(s.identity.backgroundPollMs, () =>
      request("background-rows"),
    );
  });
  $effect(() => {
    const revision = s.sections.scheduled?.revision;
    const source = s.sections.scheduled;
    if (revision != null)
      void s.ask("scheduled-rows", { revision }).catch(() => {
        if (source === s.sections.scheduled) s.stale = t("stale");
      });
  });
</script>

<!-- Stock Action inline/prose subset: keep code literal and emit only escaped text. -->
{#snippet prose(text: string)}
  {#each text.split(/(```[\s\S]*?(?:```|$)|`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/) as part, i}{#if i % 2 === 0}{part}{:else if part.startsWith("[")}<a data-no-drag=""
        href={part.slice(part.indexOf("](") + 2, -1)}
        target="_blank"
        rel="noopener noreferrer"
      >
        {part.slice(1, part.indexOf("]("))}
      </a>{:else if part.startsWith("**")}<strong>
        {part.slice(2, -2)}
      </strong>{:else if part.startsWith("```")}<CodeBlock text={part.slice(3).replace(/^([\w.+-]+)?\r?\n/, "").replace(/\r?\n?```$/, "")} />{:else}<code>{part.slice(1, -1)}</code>{/if}{/each}
{/snippet}

{#snippet bar(value: number)}
  <div class="claw-meter">
    <i
      style:width={Math.min(full, Math.max(0, value)) + "%"}
      style:background={value >= critical
        ? "#f43f5e"
        : value >= warn
          ? "#f59e0b"
          : "#10b981"}
    ></i>
  </div>
{/snippet}
{#snippet scheduleTime(row: Task)}
  {#if row.nextRunAtMs && row.status !== "running"}
    <small>
      {row.nextRunAtMs <= now
        ? t("now")
        : t("in") + duration(now, row.nextRunAtMs)}
    </small>
  {/if}
  <small data-openclaw-meta>
    {[
      row.nextRunAtMs && row.status !== "running"
        ? t("next") +
          new Date(row.nextRunAtMs).toLocaleString(
            locale === "en" ? "en-US" : "he-IL",
            {
              weekday: "short",
              month: "short",
              day: "numeric",
              hour: "2-digit",
              minute: "2-digit",
            },
          )
        : "",
      row.createdBy ? t("by") + row.createdBy : "",
    ]
      .filter(Boolean)
      .join(" · ")}
  </small>
{/snippet}
<Layer mobile={phone.current} close={closeDialog} title="Claw">
  <header>
    <strong>Claw</strong><button data-no-drag=""
      class="compact"
      disabled={s.busy ||
        s.loading ||
        !s.identity.chatId ||
        !s.identity.messageId ||
        !s.identity.sessionId ||
        !context?.context}
      onclick={compact}
    >
      {s.busy ? t("compacting") : t("compact")}
    </button><button data-no-drag=""
      class="close"
      aria-label={t("close")}
      onclick={closeDialog}
    >
      ×
    </button>
  </header>
  <div class="claw-body" id="openclaw-status-sections">
    {#if s.message}<p role="alert">{s.message}</p>{/if}
    {#if s.loading}
      {#if s.message}<button data-no-drag="" onclick={s.retry}>{t("retry")}</button>{/if}
      <div role="status" class="claw-skeleton">
        <span class="claw-sr">{t("loading_status")}</span>
        {#each [3, 2, 1, 1, 1, 1] as lines}
          <section aria-hidden="true">
            {#each Array(lines) as _}<i></i>{/each}
          </section>
        {/each}
      </div>
    {:else if !s.fatal}
      <section id="openclaw-status-section-context">
        {#if !context}<span hidden data-openclaw-loading></span>{/if}
        <div class="line">
          <b>{t("context")}</b><small>
            {context?.provider ?? ""}
            {context?.model ?? ""}
          </small>
        </div>
        {#if context?.context}
          <div class="numbers">
            <strong>{context.context.pct}%</strong>
            <small>
              {context.context.usedTokens} / {context.context.totalTokens} {t("tokens")}
            </small>
          </div>
          {@render bar(context.context.pct)}
        {:else}<p>
            {context?.error ?? (context ? t("no_context") : t("loading"))}
          </p>{/if}
        {#if context?.goal}
          <p>{context.goal.line}</p>
          {#if context.goal.pct != null}{@render bar(context.goal.pct)}{/if}
        {/if}
        {#if context?.notice}<p role="alert">{context.notice}</p>{/if}
      </section>
      <section id="openclaw-status-section-limits">
        {#if !limits}<span hidden data-openclaw-loading></span>{/if}
        <div class="line">
          <b>{t("limits")}</b><small>
            {billingTitle}
          </small>
        </div>
        {#if limits && !limits.error && (!limits.provider || limits.provider === "?")}
          <small>{t("provider")}</small>
        {:else}
          {#each limits?.windows ?? [] as win}
            <div class="limit">
              <span>{win.label === "Week" ? t("week") : win.label === "5h" ? t("five_hours") : win.label}</span>{@render bar(win.usedPercent)}<b>
                {Math.round(win.usedPercent)}% {t("used")}
              </b><small
                title={win.resetAtMs
                  ? new Date(win.resetAtMs).toLocaleString()
                  : undefined}
              >
                {win.resetIn
                  ? t("reset") + win.resetIn
                  : ""}{#if win.resetAtMs}{" · "}{new Date(
                    win.resetAtMs,
                  ).toLocaleTimeString("en-GB", {
                    hour: "2-digit",
                    minute: "2-digit",
                  })}{/if}
              </small>
            </div>
          {:else}<small>
              {limits?.error ??
                (billingEntry ? "" : undefined) ??
                (limits?.sessionActive
                  ? t("response")
                  : limits
                    ? t("no_limits")
                    : t("loading"))}
            </small>{/each}
          {#each billingEntry?.billing ?? [] as item}<p>
              {item.label} · {item.value}
            </p>{/each}
        {/if}
      </section>
      {#each sections as { key, source, rows, shown } (key)}
        <section id={"openclaw-status-section-" + key}>
          {#if !source || source.pending}<span hidden data-openclaw-loading></span>{/if}
          <Collapsible
            bind:open={() => shown, (open) => (expanded[key] = open)}
            trigger={{ class: "fold", "data-openclaw-fold": key, "data-open": String(shown) }}
          >
            {#snippet label()}<span class="line">
            <b data-openclaw-fold-head={key}>{groups[key]}</b><small>
              {source?.available === false
                ? t("unavailable")
                : source?.error
                  ? t("error")
                  : source
                    ? source.total && source.total > rows.length
                      ? rows.length + " of " + source.total
                      : (source.total ?? rows.length)
                    : t("loading")}
              {#if key === "subagents" && source?.allThreaded && !shown && rows.some(active)}
                · {t("state_running")}
              {/if}
            </small></span>{/snippet}
            {#if source?.pending}{#if rowError}<p role="alert">{rowError}</p>
                <button data-no-drag="" onclick={loadRows}>
                    {t("retry")}
                  </button>{:else}<small>
                  {t("loading")}
                </small>{/if}{/if}
            {#if key === "agents" && rows.length}
              <small>
                {source?.recent
                  ? t("agents_recent").replace("{n}", String(source.recent))
                  : t("agents_note")}
              </small>
            {/if}
            {#each source?.errors ?? [] as error}<p role="alert">
                {error}
              </p>{/each}
            {#if source?.tasksAvailable === false}<small>
                {t("tasks_error")}
              </small>{/if}
            {#if source?.error}<p role="alert">{source.error}</p>{/if}
            {#if key === "scheduled" && source?.available === false && !source.error}<small>
                {t("schedule_unavailable")}
              </small>{/if}
            {#if key === "scheduled" && s.stale}<small>{s.stale}</small>{/if}
            {#each source?.pending ? [] : rows as row (row.id)}
              {#snippet summary()}
                <span class="line">
                  <b>{row.title}</b><small>
                    {statusLabel(row.status ?? row.state)}
                  </small>
                  {#if row.startedAt && (row.endedAt || active(row))}
                    <small>
                      {duration(row.startedAt, row.endedAt ?? now)}
                    </small>{/if}
                </span>
                {#if key === "scheduled"}
                  {#if row.message}<small>{row.message}</small>{/if}
                  {@render scheduleTime(row)}
                  {#if row.cadence}<small data-openclaw-meta>
                      {row.cadence}
                    </small>{/if}
                  {#if row.status === "failed"}<small data-openclaw-meta>
                      {(row.failedInARow ?? 0) > 1
                        ? t("failure_count").replace(
                            "{n}",
                            String(row.failedInARow),
                          )
                        : t("last_failed")}{row.error ? ": " + row.error : ""}
                    </small>{/if}
                {:else if key === "background"}
                  <small>{bgLine(row)}</small>
                {:else}
                  <small>
                    {row.error ||
                      row.progressSummary ||
                      row.terminalSummary ||
                      row.preview ||
                      row.message ||
                      ""}
                  </small>
                {/if}
              {/snippet}
              {#if row.childSessionKey || row.agent || key === "agents"}<button data-no-drag=""
                  class="claw-row" data-openclaw-row={row.id} data-openclaw-bg-row={key === "background" ? row.id : undefined}
                  onclick={(e) => inspect(row, e.currentTarget)}
                >
                  {@render summary()}
                </button>
              {:else if row.command}<Collapsible
                  data-openclaw-bg-row={row.id}
                  label={summary}
                  trigger={{ class: "claw-row", title: !phone.current && hover.current ? row.command : undefined }}
                >
                  <CodeBlock command text={row.command} />
                </Collapsible>
              {:else}<div class="claw-row" data-openclaw-bg-row={key === "background" ? row.id : undefined}>{@render summary()}</div>{/if}
            {:else}{#if !source?.pending && !source?.error && source?.available !== false}<small>
                  {!source
                    ? t("loading")
                    : key === "agents" && source.recent
                      ? t("agents_none_recent").replace(
                          "{n}",
                          String(source.recent),
                        )
                      : empty[key]}
                </small>{/if}{/each}
          </Collapsible>
        </section>
      {/each}
      <section id="openclaw-status-section-thinking">
        {#if !thinking}<span hidden data-openclaw-loading></span>{/if}
        <label class="line">
          {t("thinking")}<select data-no-drag=""
            id="openclaw-thinking-default"
            aria-describedby="claw-thinking-note"
            disabled={saving || !thinking?.levels}
            value={thinking?.current}
            onchange={(e) => save(e.currentTarget)}
          >
            {#each thinking?.levels ?? [] as level}
              <option value={level}>
                {level === thinking?.unset ? t("default") : level}
              </option>
            {/each}
            {#if retained && !thinking?.levels?.includes(retained)}
              <option value={retained} disabled>
                {retained}{known
                  ? t("not_offered").replace("{model}", modelName)
                  : t("unchecked")}
              </option>
            {/if}
          </select>
        </label>
        <small id="claw-thinking-note" role="status">
          {#if thinking?.error}{thinking.error}
          {:else if saving}{t("saving")}
          {:else if saved && (savedFor === thinking || (s.savedLevel === thinking?.current && s.savedLevel !== undefined))}{saved}
          {:else if thinking}{t("thinking_note")}
            {sourceNote}
            {#if thinking.unsupported}
              {t(known ? "retained_known" : "retained_unknown")
                .replace("{model}", modelName)
                .replace("{level}", thinking.current ?? "")}
            {/if}
          {/if}
        </small>
      </section>
    {/if}
  </div>
  <footer>
    <small>
      {s.fetched ? t("updated") + clockTime(s.fetched) : t("loading")}
      {s.source ? t("via") + s.source : ""}
    </small>
    {#if s.identity.controlUiUrl}<a data-no-drag=""
        href={s.identity.controlUiUrl}
        target="_blank"
        rel="noopener noreferrer"
      >
        {t("open")}
      </a>{/if}
    <button data-no-drag=""
      disabled={s.loading}
      aria-label={t("refresh")}
      onclick={() => void request("status")}
    >
      ↻
    </button>
  </footer>
  {#if task}
    <Layer mobile={phone.current} detail close={back} title={t("details")}>
      <header>
        <button data-no-drag="" onclick={back}>{t("back")}</button><strong>
          {task?.title ?? t("details")}
        </strong>
      </header>
      <div class="claw-body" bind:this={scroller}>
        <small id="openclaw-drawer-chip" data-task-state>
          {statusLabel(task?.status ?? task?.state)}
        </small>
        <div id="openclaw-drawer-meta">
          <small data-openclaw-meta-info>
            {task?.model ?? ""}{task?.model && parent ? " · " : ""}
            {#if parent}
              {t(task?.model ? "from" : "from_standalone")}
              {#if parent.chatId}
                <a data-no-drag=""
                  data-openclaw-parent="1"
                  class="underline"
                  onclick={followChat}
                  href={"/c/" + encodeURIComponent(parent.chatId)}
                >
                  {parent.title}
                </a>
              {:else if parent.childKey}
                <button data-no-drag=""
                  type="button"
                  data-openclaw-parent="1"
                  class="underline"
                  onclick={openParent}
                >
                  {parent.title}
                </button>
              {:else}
                {parent.title}
              {/if}
            {/if}
          </small>
          {#if s.selected?.controlUiUrl}<a data-no-drag=""
              href={s.selected.controlUiUrl}
              target="_blank"
              rel="noopener noreferrer"
            >
              {t("open")}
            </a>{/if}
        </div>
        {#if !localAgent}
          <section id="openclaw-drawer-task">
            <b>{t("task")}</b>
            {#if initialFailure && !s.detail}
              <p role="alert">{t("task_error")}</p>
              <button data-no-drag="" onclick={() => void read()}>{t("retry")}</button>
            {/if}
            {#if task?.task || !initialFailure || s.detail}
              <div
                data-openclaw-block-text
                class={{ more }}
                bind:clientHeight={visibleHeight}
              >
                <div bind:offsetHeight={contentHeight}>
                  {@render prose(task?.task ?? t("loading"))}
                </div>
              </div>
              {#if more || contentHeight > visibleHeight}
                <button data-no-drag=""
                  data-openclaw-more="task"
                  onclick={(e) => {
                    if (more) e.currentTarget.previousElementSibling?.scrollTo(0, 0);
                    more = !more;
                  }}
                >
                  {more ? t("less") : t("more")}
                </button>
              {/if}
            {/if}
          </section>
        {/if}
        <div data-run id="openclaw-drawer-stream">
          {#if localAgent && task.task}<blockquote data-kind="user" dir="auto">
              <b>{t("task")}</b> <span>{@render prose(task.task)}</span>
            </blockquote>{/if}
          {#if task?.result}<div class="claw-result" data-kind="text" dir="auto">
              {@render prose(task?.result ?? "")}
            </div>{/if}
          {#if s.detail?.earlier}<div data-kind="earlier">
              {t("excluded").replace(
                "{n}",
                String(s.detail.earlier.count),
              )}<button data-no-drag="" onclick={() => read(true)}>
                {t("earlier")}
              </button>
            </div>{/if}
          {#each s.detail?.items ?? [] as item, index (item.id ? "call:" + item.id : "step:" + index)}
            {#if item.kind === "tool"}<Collapsible
                data-kind="tool"
                data-openclaw-card
                trigger={{ "data-openclaw-card-button": "" }}
              >
                {#snippet label()}{item.name}{/snippet}
                <CodeBlock text={item.args ?? ""} />
                {#if item.result == null}<small>{t("result")}</small>
                {:else}<b>{t("output")}</b><CodeBlock text={item.result} truncated={item.truncated} />{/if}
              </Collapsible>
            {:else if item.kind === "user"}<blockquote
                data-kind="user"
                dir="auto"
              >
                <b>{t("user")}</b> <span>{@render prose(item.text ?? "")}</span>
              </blockquote>
            {:else}<div data-kind="text" dir="auto">
                {#each (item.text ?? "").split(/(```[\s\S]*?(?:```|$))/) as chunk, n}
                  {#if n % 2}{@render prose(chunk)}
                  {:else}{#each chunk.split("\n\n") as block}
                  {#if block.startsWith("- ")}<ul>
                      {#each block.split("\n") as line}<li>
                          {@render prose(line.replace(/^- /, ""))}
                        </li>{/each}
                    </ul>
                  {:else if block}<p dir="auto">{@render prose(block)}</p>{/if}
                  {/each}{/if}
                {/each}
              </div>{/if}
          {/each}
          {#if s.detail && !s.detail.items?.length && !s.detail.noteText && !s.detail.error && !task?.error && !task?.result && task && !active(task)}
            <small>{t("messages")}</small>
          {/if}
          {#if task?.error || s.detail?.error}<p data-kind="error" role="alert">
              {task?.error || s.detail?.error}
            </p>
          {:else if s.detail?.note === "cli-running"}
            <p data-kind="note" data-note="working" data-openclaw-note="working">
              {t("cli_running")}{#if s.detail.latest}<small>
                  {s.detail.latest}
                </small>{/if}
            </p>
          {:else if s.detail?.note === "cli-stopped"}
            <p data-kind="note" data-note="stopped">{t("cli_stopped")}</p>
          {:else if s.detail && task && active(task)}
            <p data-kind="note" data-note="working" data-openclaw-note="working">
              {t("working_step").replace(
                "{n}",
                String(
                  1 +
                    (s.detail.items ?? []).filter((i) => i.kind === "tool")
                      .length,
                ),
              )}
            </p>
          {/if}
          {#if s.detail?.noteText}<small
              data-kind="note"
              data-note={s.detail.note}
            >
              {s.detail.note === "gone" ? t("gone") : s.detail.noteText}
            </small>{/if}
        </div>
        {#if s.detail?.fetchedAt}<small>
            {t("updated")}{clockTime(s.detail.fetchedAt)}{s.detail.source
              ? " " + t("via") + s.detail.source
              : ""}
          </small>{/if}
      </div>
    </Layer>
  {/if}
</Layer>
