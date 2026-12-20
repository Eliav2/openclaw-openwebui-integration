<script lang="ts">
  import { Dialog } from "bits-ui";
  import { Drawer } from "vaul-svelte";
  import type { Snippet } from "svelte";
  let {
    mobile,
    nested = false,
    close,
    children,
    title,
  }: {
    mobile: boolean;
    nested?: boolean;
    close: () => void;
    children: Snippet;
    title: string;
  } = $props();
  const id = $derived(
    nested ? "openclaw-drawer-root" : "openclaw-status-modal-root",
  );
  const cls = $derived("claw-window " + (nested ? "claw-detail" : ""));
  const MID = 0.68;
  const EXPANDED = 0.96;
  const snaps = [MID, EXPANDED];
  let snap = $state<number | string | null>(MID);
  // Sonner can add, stack or resize notifications after the sheet opens.
  // Observe only while expanded; never intercept or dismiss a stock toast.
  let toastBottom = $state(0);
  $effect(() => {
    if (!mobile || nested || snap !== EXPANDED) return;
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
  function change(value: boolean) {
    if (!value) close();
  }
</script>

{#if mobile}
  {#snippet surface()}
    <Drawer.Portal>
      <Drawer.Overlay
        class={nested ? "claw-scrim claw-child-scrim" : "claw-scrim"}
      />
      <Drawer.Content {id} class={cls} aria-describedby={undefined}>
        <Drawer.Title class="claw-sr">{title}</Drawer.Title>
        <Drawer.Handle
          class="claw-grab"
          style={snap === EXPANDED && toastBottom
            ? "margin-top:max(11px, calc(" + toastBottom + "px - 4dvh + 11px))"
            : undefined}
        />
        <div
          class="claw-sheet-region"
          role="presentation"
          onpointerout={(event) => {
            // Vaul releases on any bubbling pointerout. A stationary mouse
            // crosses rows under a moving touch sheet. Only the handle owns
            // a drag, so exits from the body cannot end one.
            event.stopPropagation();
          }}
          style:padding-bottom={nested
            ? undefined
            : `${(1 - Number(snap ?? MID)) * 100}dvh`}
        >
          {@render children()}
        </div>
      </Drawer.Content>
    </Drawer.Portal>
  {/snippet}
  {#if nested}
    <!-- NestedRoot's scaling callbacks reset the parent's translate to 0
         on close, losing its snap. Root nested keeps Vaul's nested lifecycle
         without taking ownership of the parent transform. -->
    <Drawer.Root nested open={true} onOpenChange={change} autoFocus handleOnly>
      {@render surface()}
    </Drawer.Root>
  {:else}
    <Drawer.Root
      open={true}
      onOpenChange={change}
      autoFocus
      handleOnly
      snapPoints={snaps}
      fadeFromIndex={0}
      bind:activeSnapPoint={snap}
      snapToSequentialPoint
    >
      {@render surface()}
    </Drawer.Root>
  {/if}
{:else}
  <Dialog.Root open={true} onOpenChange={change}>
    <Dialog.Portal>
      <Dialog.Overlay
        class={nested ? "claw-scrim claw-child-scrim" : "claw-scrim"}
      />
      <Dialog.Content {id} class={cls} aria-describedby={undefined}>
        <Dialog.Title class="claw-sr">{title}</Dialog.Title>
        {@render children()}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
{/if}
