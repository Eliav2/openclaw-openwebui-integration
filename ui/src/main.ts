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
  window.__openclawStatus?.closeDialog();
  const opener = document.activeElement;
  // composer.beginOpen.valid() owns this node until dismissal. Detaching it
  // during handoff makes the composer's observer dismiss an active dialog.
  const host = shell ?? document.createElement("div");
  if (shell) {
    for (const attr of ["id", "style", "role", "aria-label", "class"])
      host.removeAttribute(attr);
  } else document.body.append(host);
  const style = document.createElement("style");
  style.textContent = css;
  host.append(style);
  const session = new Session(identity);
  const current = () =>
    window.__openclawStatus?.identity === identity && host.isConnected;
  function closeDialog() {
    if (!current()) return;
    window.__openclawStatus = undefined;
    session.stop();
    void unmount(app).then(() => {
      host.remove();
      if (!window.__openclawStatus && opener instanceof HTMLElement)
        opener.focus({ preventScroll: true });
    });
  }
  const app = mount(App, { target: host, props: { session, closeDialog } });
  window.__openclawStatus = { identity, current, session, closeDialog };
  if (pending) pending.dismiss = closeDialog;
}
