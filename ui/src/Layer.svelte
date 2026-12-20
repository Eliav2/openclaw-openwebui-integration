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
        <Drawer.Handle class={snap === EXPANDED ? "claw-grab claw-high" : "claw-grab"} />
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
    <Drawer.NestedRoot open={true} onOpenChange={change} autoFocus handleOnly>
      {@render surface()}
    </Drawer.NestedRoot>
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
