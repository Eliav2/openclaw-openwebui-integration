<script lang="ts">
  import Drawer from "../src/Drawer.svelte";
  import Collapsible from "../src/Collapsible.svelte";
  let snap = $state<number | string | null>(Number(location.hash.slice(1)));
  let depth = $state(0);
  function next() {
    history.pushState({ depth: ++depth }, "");
  }
</script>

<svelte:window onpopstate={(e) => (depth = e.state?.depth ?? 0)} />
{#snippet level(i: number)}
  {#if depth >= i}
    <Drawer
      bind:open={
        () => true,
        (v) => {
          if (!v) history.back();
        }
      }
      class={i === 1
        ? "claw-window"
        : i === 2
          ? "claw-window claw-detail"
          : "claw-window claw-detail compact-test"}
      snapPoints={i === 1 ? [0.68, 0.96] : undefined}
      bind:snapPoint={
        () => (i === 1 ? snap : undefined),
        (v) => {
          if (i === 1) snap = v ?? null;
        }
      }
      snapToSequentialPoints
      draggable={false}
      grabber={{ class: "claw-grab" }}
    >
      {#snippet title()}Level {i}{/snippet}
      <div class="claw-sheet-region">
        <div class="claw-body">
          <input aria-label="Field" />
          <button onclick={next}>Open {i}</button>
          <Collapsible>
            {#snippet label()}Steps{/snippet}
            {#each Array(50) as _, n}<p>Step {n}</p>{/each}
          </Collapsible>
        </div>
        <footer>Updated</footer>
      </div>
      {@render level(i + 1)}
    </Drawer>
  {/if}
{/snippet}
<button onclick={next}>Start</button>
{@render level(1)}

<style>
  :global(.claw-window.compact-test) {
    height: 62dvh;
  }
</style>
