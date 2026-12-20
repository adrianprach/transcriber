<script lang="ts">
  import { Button } from "@ui-sdk/svelte/button";
  import {
    SegmentedControl,
    SegmentedControlIndicator,
    SegmentedControlItem,
  } from "@ui-sdk/svelte/segmented-control";
  import { getAppStore, type ThemeChoice } from "../lib/store.svelte";

  const store = getAppStore();

  function onThemeChange(next: string | null) {
    if (next === "light" || next === "dark" || next === "system") {
      store.setTheme(next as ThemeChoice);
    }
  }
</script>

<header class="topbar">
  <div>
    <p class="kicker brand-kicker">Offline ASR · Local server</p>
    <h1 class="brand-title">parakeet-batch</h1>
  </div>

  <div class="topbar-meta">
    <span
      class={[
        "status-pill",
        {
          "is-ok": store.ffmpegOk,
          "is-missing": store.status !== null && !store.ffmpegOk,
        },
      ]}
    >
      <span class="status-dot" aria-hidden="true"></span>
      <span>{store.status === null ? "checking ffmpeg…" : store.ffmpegOk ? "ffmpeg found" : "ffmpeg missing"}</span>
    </span>

    <span class="host-tag">{store.endpointLabel}</span>

    <Button
      onclick={() => store.openOutputFolder()}
      disabled={!store.outputDir}
    >
      Open output folder
    </Button>

    <SegmentedControl
      aria-label="Color theme"
      value={store.theme}
      onValueChange={onThemeChange}
    >
      <SegmentedControlIndicator />
      <SegmentedControlItem value="light">Paper</SegmentedControlItem>
      <SegmentedControlItem value="dark">Graphite</SegmentedControlItem>
      <SegmentedControlItem value="system">Auto</SegmentedControlItem>
    </SegmentedControl>
  </div>
</header>
