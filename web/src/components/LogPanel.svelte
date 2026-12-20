<script lang="ts">
  import {
    ScrollArea,
    ScrollAreaContent,
    ScrollAreaScrollbar,
    ScrollAreaThumb,
    ScrollAreaViewport,
  } from "@ui-sdk/svelte/scroll-area";
  import { formatLogTime } from "../lib/format";
  import { getAppStore } from "../lib/store.svelte";

  const store = getAppStore();
</script>

<section class="term" aria-label="Terminal log">
  <div class="term-head">
    <span><span class="term-prompt-dot" aria-hidden="true">●</span>$ parakeet-batch --log</span>
    <span>{store.logs.length} line{store.logs.length === 1 ? "" : "s"}</span>
  </div>

  <ScrollArea class="term-scroll" stickToEnd type="hover">
    <ScrollAreaViewport class="term-viewport" role="region" aria-label="Activity log">
      <ScrollAreaContent>
        <div class="term-lines">
          {#each store.logs as line (line.seq)}
            <div class="term-line">
              <span class="term-time">{formatLogTime(line.t)}</span>
              <span class={`term-text level-${line.level}`}>{line.text}</span>
            </div>
          {/each}
        </div>
        <div class="term-cursor-line" aria-hidden="true">
          <span>$</span>
          <span class="term-cursor"></span>
        </div>
      </ScrollAreaContent>
    </ScrollAreaViewport>
    <ScrollAreaScrollbar orientation="vertical">
      <ScrollAreaThumb />
    </ScrollAreaScrollbar>
  </ScrollArea>
</section>
