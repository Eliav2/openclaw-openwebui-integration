<script lang="ts">
  import { direction, locale } from "./locale";
  import { LocaleProvider } from "@ark-ui/svelte/locale";
  import { Dialog } from "@ark-ui/svelte/dialog";
  import Drawer from "./Drawer.svelte";
  import { Portal } from "@ark-ui/svelte/portal";
  import type { Snippet } from "svelte";
  let {
    mobile,
    detail = false,
    close,
    children,
    title,
  }: {
    mobile: boolean;
    detail?: boolean;
    close: () => void;
    children: Snippet;
    title: string;
  } = $props();
  const testId = $derived(
    detail ? "openclaw-drawer-root" : "openclaw-status-modal-root",
  );
  const cls = $derived("claw-window " + (detail ? "claw-detail" : ""));
  const MID = 0.68;
  const EXPANDED = 0.96;
  const snaps = [MID, EXPANDED];
  let snap = $state<number | string | null>(MID);
  // Sonner can add, stack or resize notifications after the sheet opens.
  // Observe only while expanded; never intercept or dismiss a stock toast.
  let toastBottom = $state(0);
  $effect(() => {
    if (!mobile || detail || snap !== EXPANDED) return;
    const selector = "[data-sonner-toast]";
    function measure() {
      let bottom = 0;
      for (const toast of document.querySelectorAll<HTMLElement>(selector)) {
        if (
          toast.dataset.visible === "false" ||
          toast.dataset.removed === "true"
        )
          continue;
        const rect = toast.getBoundingClientRect();
        if (rect.top < innerHeight / 2 && rect.width)
          bottom = Math.max(bottom, rect.bottom);
      }
      toastBottom = bottom;
    }
    const resize = new ResizeObserver(measure);
    function track() {
      resize.disconnect();
      document
        .querySelectorAll(selector)
        .forEach((node) => resize.observe(node));
      measure();
    }
    const changes = new MutationObserver((records) => {
      if (
        records.some(
          (r) =>
            (r.target instanceof Element &&
              r.target.closest("[data-sonner-toaster]")) ||
            [...r.addedNodes, ...r.removedNodes].some(
              (n) =>
                n instanceof Element &&
                (n.matches(selector) || n.querySelector(selector)),
            ),
        )
      )
        track();
    });
    changes.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["data-visible", "data-removed", "data-expanded"],
    });
    track();
    window.addEventListener("resize", measure);
    document.addEventListener("transitionend", measure, true);
    return () => {
      resize.disconnect();
      changes.disconnect();
      window.removeEventListener("resize", measure);
      document.removeEventListener("transitionend", measure, true);
      toastBottom = 0;
    };
  });
  const shade = $derived(detail ? "claw-scrim claw-child-scrim" : "claw-scrim");
  function change({ open }: { open: boolean }) {
    if (!open) close();
  }
</script>

<LocaleProvider {locale}>
  {#if mobile}
    {#snippet titleText()}{title}{/snippet}
    <Drawer
      title={titleText}
      bind:open={() => true, (open) => change({ open })}
      snapPoints={detail ? undefined : snaps}
      bind:snapPoint={
        () => (detail ? undefined : snap),
        (value) => {
          if (!detail) snap = value ?? MID;
        }
      }
      snapToSequentialPoints
      data-testid={testId}
      class={cls}
      draggable={false}
      grabber={{
        class: "claw-grab",
        style:
          snap === EXPANDED && toastBottom
            ? "margin-top:max(11px, calc(" + toastBottom + "px - 4dvh + 11px))"
            : undefined,
      }}
    >
      <div class="claw-sheet-region">{@render children()}</div>
    </Drawer>
  {:else}
    <Dialog.Root defaultOpen onOpenChange={change}>
      <Portal>
        <Dialog.Backdrop class={shade} />
        <Dialog.Positioner>
          <Dialog.Content data-testid={testId} class={cls} dir={direction()}>
            <Dialog.Title class="claw-sr">{title}</Dialog.Title>
            {@render children()}
          </Dialog.Content>
        </Dialog.Positioner>
      </Portal>
    </Dialog.Root>
  {/if}
</LocaleProvider>
