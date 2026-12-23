<script module lang="ts">
  const stackKey = Symbol("drawer stack");
</script>

<script lang="ts">
  import { Drawer as Ark } from "@ark-ui/svelte/drawer";
  import { Portal } from "@ark-ui/svelte/portal";
  import { getContext, setContext, type Snippet } from "svelte";
  import { direction } from "./locale";
  let {
    open = $bindable(false),
    snapPoint = $bindable(),
    snapPoints,
    snapToSequentialPoints,
    draggable = true,
    grabber,
    title,
    children,
    ...contentProps
  }: {
    open?: boolean;
    snapPoint?: number | string | null;
    snapPoints?: (number | string)[];
    snapToSequentialPoints?: boolean;
    draggable?: boolean;
    grabber?: { class?: string; style?: string };
    title: Snippet;
    children: Snippet;
    class?: string;
    "data-testid"?: string;
  } = $props();
  const first = !getContext(stackKey);
  setContext(stackKey, true);
  const dir = direction();
  // Focus the named dialog, not the first input (mobile keyboard).
  let content = $state<HTMLElement | null>(null);
</script>

{#snippet layer()}
  <Ark.Root
    lazyMount
    unmountOnExit
    bind:open
    bind:snapPoint
    {snapPoints}
    {snapToSequentialPoints}
    initialFocusEl={() => content}
  >
    <Portal>
      {#if first}<Ark.Backdrop class="claw-scrim" />{/if}
      <Ark.Indent>
        <Ark.Positioner>
          <Ark.Content
            {...contentProps}
            class={["claw-drawer", contentProps.class]}
            data-stack-child={!first || undefined}
            bind:ref={content}
            {dir}
            {draggable}
          >
            <div class="claw-popup">
              <Ark.Title class="claw-sr" {dir}>{@render title()}</Ark.Title>
              <Ark.Grabber {...grabber} {dir}>
                <Ark.GrabberIndicator />
              </Ark.Grabber>
              {@render children()}
            </div>
          </Ark.Content>
        </Ark.Positioner>
      </Ark.Indent>
    </Portal>
  </Ark.Root>
{/snippet}
{#if first}
  <Ark.Stack>{@render layer()}</Ark.Stack>
{:else}
  {@render layer()}
{/if}
