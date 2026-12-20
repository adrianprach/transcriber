<script lang="ts">
  import { onDestroy, onMount } from "svelte";
  import { Button } from "@ui-sdk/svelte/button";
  import {
    Toast,
    ToastDescription,
    ToastRegion,
    ToastTitle,
    createToaster,
  } from "@ui-sdk/svelte/toast";
  import DropZone from "./components/DropZone.svelte";
  import Header from "./components/Header.svelte";
  import LogPanel from "./components/LogPanel.svelte";
  import ModelSection from "./components/ModelSection.svelte";
  import OutputSection from "./components/OutputSection.svelte";
  import QueuePanel from "./components/QueuePanel.svelte";
  import { EXPIRED_MSG, OFFLINE_MSG } from "./lib/api";
  import { AppStore, setAppStore } from "./lib/store.svelte";

  const toaster = createToaster();
  const store = new AppStore((kind, title, description) => {
    if (kind === "error") toaster.error(title, { description });
    else if (kind === "warn") toaster.warning(title, { description });
    else if (kind === "success") toaster.success(title, { description });
    else toaster.info(title, { description });
  });
  setAppStore(store);

  const hintId = "start-queue-hint";

  onMount(() => {
    void store.init();
  });

  onDestroy(() => {
    store.destroy();
    toaster.dismiss();
  });
</script>

<div class="shell">
  <Header />
  <div class="dot-rule" aria-hidden="true"></div>

  {#if store.expired || store.offline || (store.status && (!store.ffmpegOk || !store.nativeOk))}
    <div class="banners" role="alert">
      {#if store.expired}
        <div class="banner is-error">{EXPIRED_MSG}</div>
      {:else if store.offline}
        <div class="banner is-error">{OFFLINE_MSG}</div>
      {/if}

      {#if store.status && !store.ffmpegOk}
        <div class="banner">
          {store.status.ffmpeg?.message ?? "ffmpeg was not found."}
          {#if store.status.ffmpeg?.install}
            Install with <code>{store.status.ffmpeg.install}</code>.
          {/if}
        </div>
      {/if}

      {#if store.status && !store.nativeOk}
        <div class="banner is-error">
          {store.status.native?.message ?? "Native transcribe.cpp library was not found."}
          Run <code>parakeet-batch fetch-engine</code> or <code>./setup.sh</code>.
        </div>
      {/if}
    </div>
  {/if}

  <main class="workspace">
    <div class="col-left">
      <DropZone />
      <QueuePanel />
      <div class="dot-rule" aria-hidden="true"></div>
      <LogPanel />
    </div>

    <aside class="col-right" aria-label="Transcription settings">
      <ModelSection />
      <OutputSection />

      <div class="start-wrap">
        <Button
          class="btn-start"
          disabled={!store.canStartQueue}
          focusableWhenDisabled
          aria-describedby={hintId}
          onclick={() => store.startQueue()}
        >
          Start the queue <span class="arrow" aria-hidden="true">→</span>
        </Button>
        <p id={hintId} class="start-hint">
          {#if store.submittingQueue}
            Starting…
          {:else if store.startDisabledReason}
            {store.startDisabledReason}
          {:else}
            Ready to transcribe {store.readyStaged.length} file{store.readyStaged.length === 1 ? "" : "s"}.
          {/if}
        </p>
      </div>
    </aside>
  </main>

  <ToastRegion {toaster}>
    <Toast>
      <ToastTitle />
      <ToastDescription />
    </Toast>
  </ToastRegion>
</div>
