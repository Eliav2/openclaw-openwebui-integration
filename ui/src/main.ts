import css from "./style.css?inline";
import { mount, unmount } from "svelte";
import App from "./App.svelte";
import { Session, type Identity } from "./adapter.svelte";
type Pending = {
  accept: (identity: Identity) => HTMLElement | null;
  dismiss?: () => void;
};
type Active = {
  identity: Identity;
  current: () => boolean;
  closeDialog: () => void;
  session: Session;
};
declare global {
  interface Window {
    __openclawPageId?: string;
    __openclawComposerBtn?: { opening: () => Pending | undefined };
    __openclawStatus?: Active;
    // Every inline action loads a new copy. The outgoing portal still owns
    // focus and scroll until it unmounts, even across bundle instances.
    __openclawStatusClosing?: Promise<void>;
  }
}
export function open(identity: Identity) {
  if (identity.pageId && identity.pageId !== window.__openclawPageId) return;
  const pending = identity.openId
    ? window.__openclawComposerBtn?.opening()
    : undefined;
  const shell = pending?.accept(identity);
  if (identity.openId && !shell) {
    if (window.__openclawStatus?.identity.dialogId !== identity.dialogId)
      new Session(identity).stop();
    return;
  }
  if (shell && pending) {
    const active = window.__openclawStatus;
    if (active && active.session.loading && active.current()) {
      Object.assign(active.identity, identity);
      active.session.message = "";
      active.session.loading = false;
      return;
    }
  }
  mountFrame(identity);
}

export function loading(
  host: HTMLElement,
  chatId: string,
  dismiss: () => void,
  retry: () => void,
  trigger?: () => HTMLElement | null,
) {
  return mountFrame(
    {
      chatId,
      dialogId: "",
      messageId: "",
      sessionId: "",
      owuiModel: "",
      subagentPollMs: 0,
      backgroundPollMs: 0,
    },
    host,
    dismiss,
    retry,
    trigger,
  );
}

function mountFrame(
  identity: Identity,
  host: HTMLElement = document.createElement("div"),
  dismiss?: () => void,
  retry?: () => void,
  trigger?: () => HTMLElement | null,
) {
  const previous = window.__openclawStatus;
  const exitingDetail = previous && history.state?.clawDetail;
  previous?.closeDialog();
  const opener = document.activeElement;
  if (!host.isConnected) document.body.append(host);
  const style = document.createElement("style");
  style.textContent = css;
  host.append(style);
  const session = new Session(identity);
  identity = session.identity;
  session.loading = !!retry;
  session.retry = retry;
  const current = () =>
    window.__openclawStatus?.identity === identity && host.isConnected;
  let app: ReturnType<typeof mount> | undefined;
  let teardown: AbortController;
  let rewind: Promise<void> | undefined;
  function beforeRewind() {
    rewind = nextPop();
  }
  function nextPop() {
    teardown = new AbortController();
    return new Promise<void>((resolve) => {
      window.addEventListener("popstate", () => resolve(), {
        once: true,
        signal: teardown.signal,
      });
    });
  }
  function closeDialog() {
    if (!current()) return;
    window.__openclawStatus = undefined;
    if (identity.dialogId) session.stop();
    dismiss?.();
    if (!app) {
      host.remove();
      return;
    }
    const finished = (async () => {
      await unmount(app, { outro: true });
      await rewind;
    })();
    waitForClose(finished, () => {
      host.remove();
      const target = trigger ? trigger() : opener;
      if (!window.__openclawStatus && target instanceof HTMLElement)
        target.focus({ preventScroll: true });
    });
  }
  function waitForClose(finished: Promise<void>, cleanup?: () => void) {
    // A failed outro can strand unmount itself, before history even runs.
    // Bound both together so later opens never inherit a stuck promise.
    let fallback: ReturnType<typeof setTimeout>;
    const deadline = new Promise<void>((resolve) => {
      fallback = setTimeout(resolve, 1000);
    });
    window.__openclawStatusClosing = Promise.race([finished, deadline])
      .catch(console.error)
      .then(() => {
        clearTimeout(fallback);
        teardown?.abort();
        delete window.__openclawStatusClosing;
        cleanup?.();
      });
  }
  function show() {
    if (current())
      app = mount(App, {
        target: host,
        props: { session, closeDialog, beforeRewind },
      });
  }
  window.__openclawStatus = { identity, current, session, closeDialog };
  // A detail may have queued Back without publishing a portal promise.
  // Don't push the new root onto the entry that is about to be popped.
  if (
    exitingDetail &&
    history.state?.clawDetail === exitingDetail &&
    !window.__openclawStatusClosing
  ) {
    waitForClose(nextPop());
  }
  const closing = window.__openclawStatusClosing;
  if (closing) void closing.then(show);
  else show();
  return session;
}
