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
  const Sheet = $derived(nested ? Drawer.NestedRoot : Drawer.Root);
  const cls = $derived("claw-window " + (nested ? "claw-detail" : ""));
  function change(value: boolean) {
    if (!value) close();
  }
</script>

{#if mobile}
  <Sheet open={true} onOpenChange={change} autoFocus handleOnly>
    <Drawer.Portal>
      <Drawer.Overlay
        class={nested ? "claw-scrim claw-child-scrim" : "claw-scrim"}
      />
      <Drawer.Content {id} class={cls} aria-describedby={undefined}>
        <Drawer.Title class="claw-sr">{title}</Drawer.Title>
        <Drawer.Handle class="claw-grab" />
        {@render children()}
      </Drawer.Content>
    </Drawer.Portal>
  </Sheet>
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
