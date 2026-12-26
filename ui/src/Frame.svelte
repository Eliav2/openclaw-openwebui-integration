<script lang="ts">
  import type { ComponentProps } from "svelte";
  import App from "./App.svelte";

  // An outro on unmount itself cannot be interrupted. Keep a disposable
  // parent so a suspended tab cannot strand the outgoing focus trap.
  const props: ComponentProps<typeof App> = $props();
  let visible = $state(true);
  let removed: () => void;
  export function leave() {
    visible = false;
    return new Promise<void>((resolve) => (removed = resolve));
  }
</script>

{#if visible}
  <App {...props} onRemoved={() => removed?.()} />
{/if}
