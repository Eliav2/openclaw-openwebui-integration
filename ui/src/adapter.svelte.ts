export type Identity = {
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
  command?: string;
  failedInARow?: number;
  task?: string;
  startedAt?: number;
  endedAt?: number;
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
  errors?: string[];
  tasksAvailable?: boolean;
  tasks?: Task[];
  rows?: Task[];
  agents?: Task[];
  total?: number;
  available?: boolean;
  pending?: boolean;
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
export type ChildList =
  | { state: "loading"; rows: Task[] }
  | { state: "ready"; rows: Task[] }
  | { state: "error"; rows: Task[]; error: string };

export type Detail = Source & {
  children?: { rows: Task[]; error?: string };
  childSessionKey: string;
  task: Task;
  parent?: null | { title: string; chatId?: string; childKey?: string };
  items?: {
    kind: string;
    name?: string;
    text?: string;
    args?: string;
    result?: string | null;
  }[];
  noteText?: string;
  earlier?: { count: number; more: boolean };
};
const BURST = 30,
  WINDOW_MS = 10000;
export class Session {
  identity: Identity;
  sections = $state<Partial<Sections>>({});
  detail = $state<Detail>();
  get children(): ChildList {
    const list = this.detail?.children;
    const error = list?.error ?? this.detail?.error;
    if (error) return { state: "error", rows: list?.rows ?? [], error };
    if (!list) return { state: "loading", rows: [] };
    return { state: "ready", rows: list.rows };
  }
  selected = $state<Task>();
  message = $state("");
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
    this.identity = identity;
  }
  fill<K extends keyof Sections>(key: K, data: Sections[K]) {
    if (key === "background") {
      const next = data as Group;
      const previous = this.sections.background;
      if (next.refill && next.errors?.length && previous?.rows) {
        this.sections.background = { ...previous, errors: next.errors };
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
    if (data.source) this.source = data.source;
    if (data.fetchedAt) this.fetched = data.fetchedAt;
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
    this.identity.dialogId = dialogId;
    this.savedLevel = undefined;
    this.sections = {};
    this.busy = false;
    this.message = "";
  }
  stop() {
    this.abort.abort();
    void this.ask("status-closed").catch(() => {});
  }
}
