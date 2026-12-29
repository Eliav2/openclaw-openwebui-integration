<script module lang="ts">
  const stackKey = Symbol("drawer stack");
</script>

<script lang="ts">
  import { Drawer as Ark } from "@ark-ui/svelte/drawer";
  import { Portal } from "@ark-ui/svelte/portal";
  import { onDestroy, getContext, setContext, type Snippet } from "svelte";
  import { phoneQuery } from "./viewport";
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
  const parents = getContext<(() => HTMLElement | null)[]>(stackKey) ?? [];
  const first = !parents.length;
  setContext(stackKey, [...parents, () => content]);
  function clearExit() {
    content?.removeAttribute("data-leaving");
    backdrop?.removeAttribute("data-leaving");
    for (const get of parents) {
      const node = get();
      node?.removeAttribute("data-returning");
      node?.style.removeProperty("--return-height");
      node?.style.removeProperty("--return-progress");
    }
  }
  onDestroy(clearExit);
  // A resumed block gets an intro but never ran its destroy callbacks.
  function resume(_node: HTMLElement) {
    if (content?.hasAttribute("data-leaving")) clearExit();
    return { duration: 0 };
  }
  const dir = direction();
  // Focus the named dialog, not the first input (mobile keyboard).
  let content = $state<HTMLElement | null>(null);
  let backdrop = $state<HTMLElement | null>(null);
  // Decide before Zag handles pointerdown. A scroll owns its entire gesture,
  // even if the list reaches the top before the finger lifts.
  let press: { id: number; x: number; y: number; moved: boolean } | undefined;
  function startPress(event: PointerEvent) {
    const body = (event.target as Element).closest<HTMLElement>(".claw-body");
    if (body) body.toggleAttribute("data-no-drag", body.scrollTop > 0);
    // Let the browser distinguish touch and pen taps from drags.
    press =
      event.pointerType === "mouse"
        ? { id: event.pointerId, x: event.clientX, y: event.clientY, moved: false }
        : undefined;
  }
  // Track the pointer, not the moving sheet. Returning to the same button
  // after a drag is not a click, but a stationary press during a snap is.
  const clickSlop = 5;
  function trackPress(event: PointerEvent) {
    if (!press || press.moved || press.id !== event.pointerId || !event.buttons) return;
    press.moved = Math.hypot(event.clientX - press.x, event.clientY - press.y) > clickSlop;
  }
  function guardClick(event: MouseEvent) {
    const moved = press?.moved;
    press = undefined;
    if (event.detail && moved) {
      event.preventDefault();
      event.stopPropagation();
    }
  }
  // Portal owns a separate Svelte mount. Keep it alive through the
  // parent's outro, including Back and Escape (not just swipe dismiss).
  function leave(_node: HTMLElement) {
    // A desktop dialog takes focus immediately. Hidden tabs may never
    // advance an outro, leaving two focus traps on the same page.
    if (
      !content ||
      document.hidden ||
      !matchMedia(phoneQuery).matches ||
      matchMedia("(prefers-reduced-motion: reduce)").matches
    )
      return { duration: 0 };
    content.dataset.leaving = "";
    if (backdrop) backdrop.dataset.leaving = "";
    const rear = parents.at(-1)?.();
    if (rear) {
      rear.dataset.returning = "";
      for (const get of parents.slice(0, -1)) {
        get()?.style.setProperty("--return-progress", "1");
        get()?.style.setProperty("--return-height", rear.offsetHeight + "px");
      }
    }
    return { duration: 200 };
  }
</script>

{#snippet layer()}
  <div in:resume|global out:leave|global></div>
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
      {#if first}<Ark.Backdrop class="claw-scrim" bind:ref={backdrop} />{/if}
      <Ark.Indent>
        <Ark.Positioner>
          <Ark.Content
            {...contentProps}
            class={["claw-drawer", contentProps.class]}
            data-stack-child={!first || undefined}
            bind:ref={content}
            {dir}
            {draggable}
            onpointerdowncapture={startPress}
            onpointermovecapture={trackPress}
            onclickcapture={guardClick}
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
