<script module lang="ts">
  // Show success or failure briefly before restoring the Copy code label.
  const COPY_FEEDBACK_MS = 2000;
</script>

<script lang="ts">
  import { onDestroy } from "svelte";
  import { t } from "./locale";

  let { text, command = false, truncated = false }: {
    text: string;
    command?: boolean;
    truncated?: boolean;
  } = $props();
  let feedback = $state("");
  let timer: ReturnType<typeof setTimeout>;
  onDestroy(() => clearTimeout(timer));

  // Chromium can latch a swipe to a two-axis scroller even at its edge.
  // Keep native scrolling inside; pass only vertical movement at an edge to Status.
  let previous: Touch | undefined;
  let vertical: boolean | undefined;
  function end(event: TouchEvent & { currentTarget: HTMLPreElement }) {
    previous = undefined;
    delete event.currentTarget.dataset.touch;
  }
  function start(event: TouchEvent & { currentTarget: HTMLPreElement }) {
    event.currentTarget.dataset.touch = "";
    previous = event.touches.length === 1 ? event.touches[0] : undefined;
    vertical = undefined;
  }

  function move(event: TouchEvent & { currentTarget: HTMLPreElement }) {
    if (!previous || event.touches.length !== 1) return;
    const point = event.touches[0];
    const dy = previous.clientY - point.clientY;
    vertical ??= Math.abs(dy) > Math.abs(previous.clientX - point.clientX);
    previous = point;
    if (!vertical) return;
    const el = event.currentTarget;
    const edge = dy > 0 ? Math.ceil(el.scrollTop + el.clientHeight) >= el.scrollHeight : el.scrollTop <= 0;
    if (edge) el.closest(".claw-body")?.scrollBy(0, dy);
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      feedback = t("copied");
    } catch {
      feedback = t("copy_failed");
    }
    clearTimeout(timer);
    timer = setTimeout(() => (feedback = ""), COPY_FEEDBACK_MS);
  }
</script>

<div class="claw-code" data-no-drag="">
  {#if truncated}<small>{t("truncated")}</small>{/if}
  <button type="button" data-copy onclick={copy} aria-live="polite">
    {feedback || t("copy_code")}
  </button>
  <pre ontouchstart={start} ontouchmove={move} ontouchend={end} ontouchcancel={end} dir="ltr" data-openclaw-command={command ? "" : undefined}><code>{text}</code></pre>
</div>
