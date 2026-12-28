export const uid = () => crypto.randomUUID?.() ?? "10000000-1000-4000-8000-100000000000".replace(/[018]/g, (c) => (+c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (+c / 4)))).toString(16));
export type Identity = {
  initialTask?: Task;
  chatId: string;
  messageId: string;
  sessionId: string;
  owuiModel: string;
  dialogId: string;
  pageId?: string;
  openId?: string;
  controlUiUrl?: string;
  subagentPollMs: number;
  backgroundPollMs: number;
};
export type Task = {
  id: string;
  title: string;
  status?: string;
  state?: string;
  kind?: string;
  job?: boolean;
  command?: string;
  failedInARow?: number;
  task?: string;
  startedAt?: number | string;
  endedAt?: number | string;
  model?: string;
  error?: string;
  childSessionKey?: string;
  controlUiUrl?: string;
  preview?: string;
  progressSummary?: string;
  terminalSummary?: string;
  message?: string;
  cadence?: string;
  createdBy?: string;
  nextRunAtMs?: number;
  result?: string;
  agent?: Task;
};
type Source = { error?: string; source?: string; fetchedAt?: number };
type Group = Source & {
  recent?: number;
  refill?: boolean;
  retryRead?: boolean;
  errors?: string[];
  tasksAvailable?: boolean;
  tasks?: Task[];
  rows?: Task[];
  agents?: Task[];
  total?: number;
  available?: boolean;
  pending?: boolean;
  allThreaded?: boolean;
  revision?: number;
};
export type Sections = {
  context: Source & {
    context?: { usedTokens: string; totalTokens: string; pct: number };
    model?: string;
    provider?: string;
    notice?: string;
    goal?: { pct: number | null; line: string };
  };
  limits: Source & {
    provider?: string;
    windows?: {
      label: string;
      usedPercent: number;
      resetAtMs?: number;
      resetIn?: string;
    }[];
    sessionActive?: boolean;
    entry?: {
      name?: string;
      summary?: string;
      plan?: string;
      billing?: { label: string; value: string }[];
    };
  };
  thinking: Source & {
    levels?: string[];
    current?: string;
    unset?: string;
    model?: string | null;
    state?: "advertised" | "empty" | "unknown" | "unavailable";
    unsupported?: boolean;
    retained?: string;
  };
  background: Group;
  scheduled: Group;
  subagents: Group;
  agents: Group;
};
export type Detail = Source & {
  childSessionKey: string;
  task: Task;
  parent?: null | { title: string; chatId?: string; childKey?: string };
  items?: {
    id?: string;
    kind: string;
    name?: string;
    text?: string;
    args?: string;
    result?: string | null;
    truncated?: boolean;
  }[];
  note?: string;
  latest?: string;
  noteText?: string;
  earlier?: { count: number; more: boolean };
};
const BURST = 30,
  WINDOW_MS = 10000;
export class Session {
  identity: Identity;
  sections = $state<Partial<Sections>>({});
  detail = $state<Detail>();
  selected = $state<Task>();
  message = $state("");
  loading = $state(false);
  fatal = $state(false);
  retry?: () => void;
  busy = $state(false);
  stale = $state("");
  source = $state("");
  fetched = $state(0);
  detailRequest?: string;
  // Status fills carry no write revision. A confirmed local write wins
  // within this dialog only; Refresh/Compact starts a new epoch.
  savedLevel?: string;
  private calls: number[] = [];
  private halted = false;
  private abort = new AbortController();
  constructor(identity: Identity) {
    this.identity = $state(identity);
  }
  fill<K extends keyof Sections>(key: K, data: Sections[K]) {
    const previousAt = this.sections[key]?.fetchedAt;
    if (previousAt && data.fetchedAt && previousAt > data.fetchedAt) return;
    if (key === "background") {
      const next = data as Group;
      const previous = this.sections.background;
      if (next.refill && next.errors?.length && previous?.rows) {
        this.sections.background = { ...previous, retryRead: true };
        return;
      }
    }
    if (key === "thinking" && this.savedLevel !== undefined) {
      const next = data as Sections["thinking"];
      next.current = this.savedLevel;
      next.unsupported = !next.levels?.includes(this.savedLevel);
      next.retained = this.sections.thinking?.retained;
    }
    this.sections[key] = data;
    if (data.fetchedAt && data.fetchedAt >= this.fetched) {
      this.source = data.source ?? "";
      this.fetched = data.fetchedAt;
    }
    if (key === "scheduled") this.stale = "";
  }
  show(task: Task) {
    this.selected = task;
    this.detail = undefined;
  }
  drawerError(key: string | null, error: string, request?: string) {
    if (request && request !== this.detailRequest) return;
    if (this.selected && (!key || key === this.selected.childSessionKey))
      this.detail = {
        ...this.detail,
        task: this.detail?.task ?? this.selected,
        childSessionKey: this.selected.childSessionKey ?? "",
        error,
      };
  }
  receive(data: Detail, request?: string) {
    if (request && request !== this.detailRequest) return;
    if (data.childSessionKey === this.selected?.childSessionKey)
      this.detail = { ...data, parent: data.parent ?? this.detail?.parent };
  }
  async ask(mode: string, extra: Record<string, unknown> = {}) {
    const closing = mode === "status-closed";
    if (!closing) {
      const now = Date.now();
      this.calls = this.calls.filter((at) => now - at < WINDOW_MS);
      if (this.calls.length >= BURST) this.halted = true;
      if (this.halted) throw Error("Too many requests. Reopen Status.");
      this.calls.push(now);
    }
    const headers = new Headers({ "Content-Type": "application/json" });
    try {
      const token = localStorage.getItem("token");
      if (token) headers.set("Authorization", "Bearer " + token);
    } catch {
      /* same-origin cookie */
    }
    const id = this.identity;
    const res = await fetch("/api/chat/actions/openclaw_status_action", {
      method: "POST",
      headers,
      signal: closing ? undefined : this.abort.signal,
      body: JSON.stringify({
        model: id.owuiModel,
        chat_id: id.chatId,
        id: id.messageId,
        session_id: id.sessionId,
        dialogId: id.dialogId,
        page_id: id.pageId,
        mode,
        ...extra,
      }),
    });
    if (!res.ok) throw Error("Action failed: " + res.status);
    return res.json();
  }
  fail(error: unknown) {
    this.busy = false;
    this.message = String(error);
  }
  reset(dialogId: string) {
    this.fatal = false;
    this.identity.dialogId = dialogId;
    this.savedLevel = undefined;
    this.sections = {};
    this.fetched = 0;
    this.source = this.stale = "";
    this.busy = false;
    this.message = "";
  }
  stop() {
    this.abort.abort();
    void this.ask("status-closed").catch(() => {});
  }
}
