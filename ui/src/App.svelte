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
  import { MediaQuery } from "svelte/reactivity";
  import { tick, onMount } from "svelte";
  import { t } from "./locale";
  import Layer from "./Layer.svelte";
  import type { Session, Task } from "./adapter.svelte";
  let {
    session: s,
    closeDialog,
  }: { session: Session; closeDialog: () => void } = $props();
  const phone = new MediaQuery("(max-width: 639px)");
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
  const warn = 60,
    critical = 85,
    full = 100,
    second = 1000;
  let expanded = $state<Partial<Record<Group, boolean>>>({});
  // Match stock collapsible(): choose a default on first fill only.
  // Completing a child must not remove the row under a pending tap.
  $effect(() => {
    for (const { key, source, rows } of sections) {
      if (source && expanded[key] === undefined)
        expanded[key] = rows.some(active);
    }
  });
  let sections = $derived(
    keys.map((key) => {
      const source = s.sections[key];
      const rows = source?.rows ?? source?.tasks ?? source?.agents ?? [];
      return { key, source, rows, shown: expanded[key] ?? rows.some(active) };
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
    if (!expanded.subagents) requested = undefined;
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
    } catch {
      if (source === s.sections.subagents)
        rowError = t("children_error");
    }
  }
  const minute = 60;
  function duration(start: number, end: number) {
    const seconds = Math.max(0, Math.floor((end - start) / second));
    if (seconds < minute) return seconds + "s";
    return Math.floor(seconds / minute) + "m " + (seconds % minute) + "s";
  }

  let context = $derived(s.sections.context);
  let thinking = $derived(s.sections.thinking);
  const modelName = $derived(thinking?.model || "this chat's model");
  const known = $derived(
    thinking?.state === "advertised" || thinking?.state === "empty",
  );
  const sourceNote = $derived(
    thinking?.state
      ? {
          advertised: `The levels are the ones the Gateway offers for ${modelName}.`,
          empty: `The Gateway offers no thinking levels for ${modelName}.`,
          unknown: `The Gateway lists no thinking levels for ${modelName}.`,
          unavailable:
            "Could not read the thinking levels from the Gateway; only Model default can be saved now.",
        }[thinking.state]
      : "",
  );
  let limits = $derived(s.sections.limits);
  const retained = $derived(
    thinking?.unsupported ? thinking.current : thinking?.retained,
  );
  let task = $derived(s.detail?.task ?? s.selected);
  const ago = (date: number) =>
    Math.max(0, Math.floor((now - date) / second)) + "s";
  onMount(() => {
    const clock = setInterval(() => (now = Date.now()), second);
    const openedAt = location.href;
    const rootEntry =
      (s.loading || s.identity.initialTask) && phone.current ? crypto.randomUUID() : undefined;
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
      if (!rootEntry) return releaseEntry();
      // Never rewind a router navigation. If the router already pushed
      // another chat, skip our stranded layers when Back reaches them.
      const depth = entry && history.state?.clawDetail === entry ? 2 : 1;
      if (
        !handedOff &&
        history.state?.clawRoot === rootEntry &&
        location.href === openedAt
      ) {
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
      if (res.status !== "ok") throw Error(res.detail || "Not saved");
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
      const detailRequest = crypto.randomUUID();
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
  function releaseEntry() {
    const owned = entry && history.state?.clawDetail === entry;
    entry = undefined;
    if (owned && !handedOff) history.back();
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
      entry = crypto.randomUUID();
      history.pushState({ ...history.state, clawDetail: entry }, "");
    }
    trigger = el;
    openTask(row);
  }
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
    if (!bg?.errors?.length && !bg?.rows?.some(active)) return;
    return follow(s.identity.backgroundPollMs, () =>
      request("background-rows"),
    );
  });
  $effect(() => {
    const revision = s.sections.scheduled?.revision;
    if (revision != null) void request("scheduled-rows", { revision });
  });
</script>

<!-- Stock Action inline/prose subset: keep code literal and emit only escaped text. -->
{#snippet prose(text: string)}
  {#each text.split(/(```[\s\S]*?(?:```|$)|`[^`\n]+`|\*\*[^*\n]+\*\*)/) as part, i}{#if i % 2 === 0}{part}{:else if part.startsWith("**")}<strong>
        {part.slice(2, -2)}
      </strong>{:else if part.startsWith("```")}<code>
        {part.slice(3).replace(/```$/, "")}
      </code>{:else}<code>{part.slice(1, -1)}</code>{/if}{/each}
{/snippet}

{#snippet bar(value: number)}
  <div class="claw-meter">
    <i
      style:width={Math.min(full, Math.max(0, value)) + "%"}
      style:background={value >= critical
        ? "#f43f5e"
        : value >= warn
          ? "#e69a17"
          : "#10b981"}
    ></i>
  </div>
{/snippet}
<Layer mobile={phone.current} close={closeDialog} title="Claw">
  <header>
    <strong>Claw</strong><button
      class="compact"
      disabled={s.busy || s.loading}
      onclick={compact}
    >
      {s.busy ? t("compacting") : t("compact")}
    </button><button class="close" aria-label={t("close")} onclick={closeDialog}>
      ×
    </button>
  </header>
  <div class="claw-body">
    {#if s.message}<p role="alert">{s.message}</p>{/if}
    {#if s.loading}
      {#if s.message}<button onclick={s.retry}>{t("retry")}</button>{/if}
      <div role="status" class="claw-skeleton">
        <span class="claw-sr">{t("loading_status")}</span>
        {#each [3, 2, 1, 1, 1, 1] as lines}
          <section aria-hidden="true">
            {#each Array(lines) as _}<i></i>{/each}
          </section>
        {/each}
      </div>
    {:else}
      <section id="openclaw-status-section-context">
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
        <div class="line">
          <b>{t("limits")}</b><small>
            {limits?.entry?.plan ?? limits?.entry?.name ?? ""}
          </small>
        </div>
        {#if limits && !limits.error && (!limits.provider || limits.provider === "?")}
          <small>{t("provider")}</small>
        {:else}
          {#each limits?.windows ?? [] as win}
            <div class="limit">
              <span>{win.label}</span>{@render bar(win.usedPercent)}<b>
                {Math.round(win.usedPercent)}%
              </b><small
                title={win.resetAtMs
                  ? new Date(win.resetAtMs).toLocaleString()
                  : undefined}
              >
                {win.resetIn ? t("reset") + win.resetIn : ""}
              </small>
            </div>
          {:else}<small>
              {limits?.error ??
                limits?.entry?.summary ??
                (limits?.sessionActive
                  ? t("response")
                  : limits
                    ? t("no_limits")
                    : t("loading"))}
            </small>{/each}
          {#each limits?.entry?.billing ?? [] as item}<p>
              {item.label} · {item.value}
            </p>{/each}
        {/if}
      </section>
      {#each sections as { key, source, rows, shown } (key)}
        <section id={"openclaw-status-section-" + key}>
          <button
            class="line fold"
            aria-expanded={shown}
            onclick={() => {
              expanded[key] = !shown;
            }}
          >
            <b>{groups[key]}</b><small>
              {source?.available === false
                ? t("unavailable")
                : source?.error
                  ? t("error")
                  : source
                    ? source.total && source.total > rows.length
                      ? rows.length + " of " + source.total
                      : (source.total ?? rows.length)
                    : t("loading")}
            </small><span>{shown ? "−" : "+"}</span>
          </button>
          {#if shown}
            {#if source?.pending}{#if rowError}<p role="alert">{rowError}</p>
                <button onclick={loadRows}>{t("retry")}</button>{:else}<small>
                  {t("loading")}
                </small>{/if}{/if}
            {#each source?.errors ?? [] as error}<p role="alert">
                {error}
              </p>{/each}
            {#if source?.tasksAvailable === false}<small>
                {t("tasks_error")}
              </small>{/if}
            {#if source?.error}<p role="alert">{source.error}</p>{/if}
            {#if key === "scheduled" && s.stale}<small>{s.stale}</small>{/if}
            {#each source?.pending ? [] : rows as row (row.id)}
              {#snippet summary()}
                <div class="line">
                  <b>{row.title}</b><small>
                    {row.status ??
                      row.state}{#if row.startedAt && (row.endedAt || active(row))}
                      {" · "}{duration(row.startedAt, row.endedAt ?? now)}{/if}
                  </small>
                </div>
                <small>
                  {row.error ||
                    row.progressSummary ||
                    row.terminalSummary ||
                    row.preview ||
                    row.message ||
                    ""}
                </small>
                {#if row.cadence}<small>{row.cadence}</small>{/if}
                {#if row.failedInARow && row.failedInARow > 1}<small>
                    Failed {row.failedInARow} times in a row
                  </small>{/if}
                {#if row.nextRunAtMs}<small>
                    {new Date(row.nextRunAtMs).toLocaleString()} · {duration(
                      now,
                      row.nextRunAtMs,
                    )} · {row.createdBy ?? ""}
                  </small>{/if}
              {/snippet}
              {#if row.childSessionKey || row.agent || key === "agents"}<button
                  class="claw-row"
                  onclick={(e) => inspect(row, e.currentTarget)}
                >
                  {@render summary()}
                </button>
              {:else if row.command}<details>
                  <summary>{@render summary()}</summary>
                  <pre dir="auto">{row.command}</pre>
                </details>
              {:else}<div class="claw-row">{@render summary()}</div>{/if}
            {:else}{#if !source?.pending && !source?.error && source?.available !== false}<small>
                  {!source
                    ? t("loading")
                    : key === "agents" && source.recent
                      ? "No Claude Code Agent calls in this chat's last " +
                        source.recent +
                        " messages."
                      : empty[key]}
                </small>{/if}{/each}
          {/if}
        </section>
      {/each}
      <section id="openclaw-status-section-thinking">
        <label class="line">
          {t("thinking")}<select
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
                  ? " (not offered by " + modelName + ")"
                  : " (saved, not checked)"}
              </option>
            {/if}
          </select>
        </label>
        <small id="claw-thinking-note" role="status">
          {#if thinking?.error}{thinking.error}
          {:else if saving}{t("saving")}
          {:else if saved && (savedFor === thinking || (s.savedLevel === thinking?.current && s.savedLevel !== undefined))}{saved}
          {:else if thinking}Your default for chats that set no level in
            Advanced Params (Reasoning Effort). Model default sends no level, so
            the model uses its own. {sourceNote}
            {#if thinking.unsupported}
              Your saved level {thinking.current} is kept{known
                ? ", but " +
                  modelName +
                  " does not offer it, so it uses its own level."
                : "; the Gateway decides at send time."}
            {/if}
          {/if}
        </small>
      </section>
    {/if}
  </div>
  <footer>
    <small>
      {s.fetched ? t("updated") + ago(s.fetched) + t("ago") : t("loading")}
      {s.source ? t("via") + s.source : ""}
    </small>
    {#if s.identity.controlUiUrl}<a
        href={s.identity.controlUiUrl}
        target="_blank"
        rel="noreferrer"
      >
        {t("open")}
      </a>{/if}
    <button
      disabled={s.loading}
      aria-label={t("refresh")}
      onclick={() => void request("status")}
    >
      ↻
    </button>
  </footer>
  {#if task}
    <Layer mobile={phone.current} nested close={back} title={t("details")}>
      <header>
        <button onclick={back}>{t("back")}</button><strong>{task?.title ?? t("details")}</strong>
      </header>
      <div class="claw-body">
        <small>{task?.status ?? task?.state} {task?.model ?? ""}</small>
        {#if parent}
          <p>
            {t("from")}
            {#if parent.chatId}
              <a
                data-openclaw-parent="1"
                class="underline"
                onclick={followChat}
                href={"/c/" + encodeURIComponent(parent.chatId)}
              >
                {parent.title}
              </a>
            {:else if parent.childKey}
              <button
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
          </p>
        {/if}
        {#if s.selected?.controlUiUrl}<a
            href={s.selected.controlUiUrl}
            target="_blank"
            rel="noreferrer"
          >
            {t("open")}
          </a>{/if}
        <section id="openclaw-drawer-task">
          <b>{t("task")}</b>
          {#if initialFailure && !s.detail}
            <p role="alert">{t("task_error")}</p>
            <button onclick={() => void read()}>{t("retry")}</button>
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
              <button data-openclaw-more="task" onclick={() => (more = !more)}>
                {more ? t("less") : t("more")}
              </button>
            {/if}
          {/if}
        </section>
        {#if task?.error || s.detail?.error}<p role="alert">
            {task?.error || s.detail?.error}
          </p>{/if}
        {#if task?.result}<p dir="auto">
            {@render prose(task?.result ?? "")}
          </p>{/if}
        {#if s.detail?.earlier}<button onclick={() => read(true)}>
            {t("earlier")}
          </button>{/if}
        {#each s.detail?.items ?? [] as item}
          {#if item.kind === "tool"}<details>
              <summary>{item.name}</summary>
              <pre dir="auto">{item.args}</pre>
              {#if item.result == null}<small>{t("result")}</small>
              {:else}<pre dir="auto">{item.result}</pre>{/if}
            </details>
          {:else if item.kind === "user"}<blockquote dir="auto"><b>{t("user")}</b> {@render prose(item.text ?? "")}</blockquote>
          {:else}<p dir="auto">{@render prose(item.text ?? "")}</p>{/if}
        {/each}
        {#if s.detail && !s.detail.items?.length && !s.detail.noteText && !s.detail.error && !task?.error && !task?.result && task && !active(task)}
          <small>{t("messages")}</small>
        {/if}
        {#if s.detail?.noteText}<small>{s.detail.noteText}</small>{/if}
      </div>
    </Layer>
  {/if}
</Layer>
