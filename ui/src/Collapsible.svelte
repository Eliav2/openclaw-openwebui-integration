<!-- The window's one way to expand: https://ark-ui.com/docs/components/collapsible
     Ark owns the open state, part ids and the wait for the closing animation;
     style.css animates to --height, which Ark measures on each open and close.
     lazyMount + unmountOnExit: closed content is not in the page. -->
<script lang="ts">
  import { Collapsible } from "@ark-ui/svelte/collapsible";
  import type { Snippet } from "svelte";
  import type { HTMLAttributes, HTMLButtonAttributes } from "svelte/elements";
  import { direction } from "./locale";
  let {
    open = $bindable(false),
    label,
    trigger = {},
    children,
    ...root
  }: {
    open?: boolean;
    label: Snippet;
    trigger?: Omit<HTMLButtonAttributes, "children">;
    children: Snippet;
  } & Omit<HTMLAttributes<HTMLDivElement>, "id" | "children"> = $props();
  // Ark gives each part the locale's direction. The window also follows the page's.
  const dir = direction();
  // Ark animates every change of `open`. Here only the user's own moves: a
  // section opened by its first data is simply open, so the window opens calm.
  // Ark calls onOpenChange for the user's changes only.
  let toggled = $state(false);
  // A second tap mid-way turns around from the height showing, not from an end.
  let content = $state<Element | null>(null);
  let from = $state(0);
  function toggle() {
    from = content?.getBoundingClientRect().height ?? 0;
    toggled = true;
  }
</script>

<Collapsible.Root
  lazyMount
  unmountOnExit
  {...root}
  {dir}
  data-toggled={toggled || undefined}
  bind:open
  style="--from: {from}px"
  onOpenChange={toggle}
>
  <!-- Ark's aria-expanded turns false only after the closing animation. -->
  <Collapsible.Trigger
    data-no-drag=""
    {...trigger}
    {dir}
    class={["claw-trigger", trigger.class]}
    aria-expanded={open}
  >
    <!-- Phrasing content only: it is in a button. -->
    <span class="claw-trigger-label">{@render label()}</span>
    <Collapsible.Indicator>
      {#snippet asChild(props)}
        <!-- Open WebUI's ChevronDown, at the size and weight of its own Collapsible. -->
        <svg
          {...props({ class: "claw-chevron" }) as object}
          xmlns="http://www.w3.org/2000/svg"
          fill="none"
          viewBox="0 0 24 24"
          stroke-width="2.75"
          stroke="currentColor"
          aria-hidden="true"
        >
          <path stroke-linecap="round" stroke-linejoin="round" d="m19.5 8.25-7.5 7.5-7.5-7.5" />
        </svg>
      {/snippet}
    </Collapsible.Indicator>
  </Collapsible.Trigger>
  <Collapsible.Content {dir} bind:ref={content} class="claw-collapsible">
    {@render children()}
  </Collapsible.Content>
</Collapsible.Root>
