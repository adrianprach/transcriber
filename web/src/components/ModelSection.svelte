<script lang="ts">
  import { Button } from "@ui-sdk/svelte/button";
  import {
    Dialog,
    DialogBackdrop,
    DialogClose,
    DialogContent,
    DialogDescription,
    DialogTitle,
    createDialogController,
  } from "@ui-sdk/svelte/dialog";
  import { Field, FieldLabel } from "@ui-sdk/svelte/field";
  import { Input } from "@ui-sdk/svelte/input";
  import { Progress, ProgressIndicator, ProgressTrack } from "@ui-sdk/svelte/progress";
  import {
    Select,
    SelectContent,
    SelectGroup,
    SelectGroupLabel,
    SelectItem,
    SelectItemIndicator,
    SelectSeparator,
    SelectTrigger,
    SelectValue,
  } from "@ui-sdk/svelte/select";
  import { baseName, formatBytes, formatEta, formatSpeed } from "../lib/format";
  import { getAppStore } from "../lib/store.svelte";

  const store = getAppStore();
  const customDialog = createDialogController();
  let customPath = $state("");
  let customError = $state("");

  async function onUseAnotherModel() {
    const handled = await store.browseModelNative();
    if (!handled) {
      customPath = store.selectedLocalModel?.path ?? "";
      customError = "";
      void customDialog.open();
    }
  }

  async function onSubmitCustomPath(event: SubmitEvent) {
    event.preventDefault();
    const ok = await store.setCustomModelPath(customPath);
    if (ok) {
      customDialog.close();
    } else {
      customError = store.modelError ?? "Could not load that GGUF file.";
    }
  }

  const loadedDetail = $derived.by(() => {
    const local = store.selectedLocalModel;
    const eng = store.engineStatus;
    const parts: string[] = [];
    if (local?.file) parts.push(local.file);
    else if (eng.model_path) parts.push(baseName(eng.model_path));
    if (eng.backend) parts.push(eng.backend);
    if (local?.size) parts.push(local.size);
    if (eng.load_s != null) parts.push(`${eng.load_s.toFixed(2)}s`);
    return parts.join(" · ");
  });

  const downloadStats = $derived.by(() => {
    const dl = store.activeDownloadForSelected;
    if (!dl) return "";
    const parts = [`${formatBytes(dl.bytes_done)} / ${formatBytes(dl.bytes_total)}`];
    const spd = formatSpeed(dl.speed_bps);
    if (spd) parts.push(spd);
    const eta = formatEta(dl.eta_s);
    if (eta && dl.state === "downloading") parts.push(eta);
    return parts.join(" · ");
  });

  const targetModelPath = $derived(
    store.selectedCatalogModel && store.catalogModelsDir
      ? `${store.catalogModelsDir}/${store.selectedCatalogModel.filename}`
      : store.selectedCatalogModel?.filename ?? "",
  );
</script>

<section class="section-card" aria-labelledby="section-model-title">
  <div class="section-head">
    <h2 id="section-model-title" class="section-label">
      <span class="section-num">01</span><span class="section-slash" aria-hidden="true">{" / "}</span>Model
    </h2>
  </div>

  <Field>
    <FieldLabel>Speech model</FieldLabel>
    <Select
      items={store.modelSelectData}
      value={store.selectedModelKey}
      placeholder="Choose a model…"
      onValueChange={(next) => {
        if (typeof next === "string" || next === null) {
          void store.selectModelKey(next);
        }
      }}
    >
      <SelectTrigger>
        <SelectValue />
        <span aria-hidden="true">▾</span>
      </SelectTrigger>
      <SelectContent>
        {#if store.localGroupItems.length > 0}
          <SelectGroup>
            <SelectGroupLabel>On this machine</SelectGroupLabel>
            {#each store.localGroupItems as item (item.value)}
              <SelectItem value={item.value}>
                {item.label}
                <SelectItemIndicator>✓</SelectItemIndicator>
              </SelectItem>
            {/each}
          </SelectGroup>
        {/if}

        {#if store.localGroupItems.length > 0 && store.downloadGroupItems.length > 0}
          <SelectSeparator />
        {/if}

        {#if store.downloadGroupItems.length > 0}
          <SelectGroup>
            <SelectGroupLabel>Available to download</SelectGroupLabel>
            {#each store.downloadGroupItems as item (item.value)}
              <SelectItem value={item.value}>
                {item.label}
                <SelectItemIndicator>✓</SelectItemIndicator>
              </SelectItem>
            {/each}
          </SelectGroup>
        {/if}
      </SelectContent>
    </Select>
  </Field>

  {#if store.modelState === "loaded"}
    <div class="model-box is-loaded" role="status">
      <div class="model-box-head">
        <span class="model-box-status">
          <span class="loaded-dot" aria-hidden="true"></span>
          <span>Loaded and ready</span>
        </span>
      </div>
      {#if loadedDetail}
        <p class="model-box-detail">{loadedDetail}</p>
      {/if}
    </div>
  {:else if store.modelState === "loading"}
    <div class="model-box" role="status">
      <div class="model-box-head">
        <span class="model-box-status">Loading model into memory…</span>
      </div>
      <Progress aria-label="Loading model" value={null}>
        <ProgressTrack>
          <ProgressIndicator />
        </ProgressTrack>
      </Progress>
      {#if store.selectedLocalModel?.file}
        <p class="model-box-detail">{store.selectedLocalModel.file}</p>
      {/if}
    </div>
  {:else if store.modelState === "downloading" || store.modelState === "verifying"}
    <div class="model-box" role="status">
      <div class="model-box-head">
        <span class="model-box-status">
          {store.modelState === "verifying" ? "Verifying GGUF file…" : "Downloading model…"}
        </span>
        <span class="mono" style="font-size: 12px;">
          {store.activeDownloadForSelected ? `${Math.round(store.activeDownloadForSelected.progress * 100)}%` : "0%"}
        </span>
      </div>
      <Progress
        aria-label="Model download progress"
        value={store.modelState === "verifying" ? null : Math.round((store.activeDownloadForSelected?.progress ?? 0) * 100)}
      >
        <ProgressTrack>
          <ProgressIndicator />
        </ProgressTrack>
      </Progress>
      <p class="model-box-detail">{downloadStats}</p>
      {#if store.activeDownloadForSelected?.resumed_from && store.activeDownloadForSelected.resumed_from > 0}
        <p class="model-box-desc">Resumed from {formatBytes(store.activeDownloadForSelected.resumed_from)} already on disk.</p>
      {/if}
      {#if store.activeDownloadForSelected}
        <div class="model-box-actions">
          <Button class="btn-subtle" onclick={() => store.cancelDownload(store.activeDownloadForSelected!.id)}>
            Cancel model download
          </Button>
        </div>
      {/if}
    </div>
  {:else if store.modelState === "load-error"}
    <div class="model-box is-error" role="alert">
      <div class="model-box-head">
        <span class="model-box-status">Could not load model</span>
      </div>
      <p class="model-box-detail">{store.engineStatus.message ?? store.modelError ?? "Unknown error."}</p>
      <div class="model-box-actions">
        <Button class="btn-subtle" onclick={() => store.loadSelectedModel()}>
          Retry load
        </Button>
      </div>
    </div>
  {:else if store.modelState === "on-disk" && store.selectedLocalModel}
    <div class="model-box">
      <div class="model-box-head">
        <span class="model-box-status">On disk · not loaded</span>
      </div>
      <p class="model-box-detail">
        {store.selectedLocalModel.file ?? baseName(store.selectedLocalModel.path)}
        {#if store.selectedLocalModel.size} · {store.selectedLocalModel.size}{/if}
      </p>
      <div class="model-box-actions">
        <Button class="btn-ink" onclick={() => store.loadSelectedModel()} disabled={!store.nativeOk}>
          Load model
        </Button>
      </div>
    </div>
  {:else if store.selectedCatalogModel}
    <div class="model-box is-missing">
      <div class="model-box-head">
        <span class="model-box-status">Not on disk</span>
        <span class="mono" style="font-size: 11.5px; color: var(--ink-muted);">{store.selectedCatalogModel.size}</span>
      </div>
      {#if store.selectedCatalogModel.description}
        <p class="model-box-desc">{store.selectedCatalogModel.description}</p>
      {/if}
      {#if store.selectedCatalogModel.languages}
        <p class="model-box-detail">Languages: {store.selectedCatalogModel.languages}</p>
      {/if}
      <p class="model-box-detail">Saves to: {targetModelPath}</p>
      {#if store.selectedCatalogModel.partial_bytes && store.selectedCatalogModel.partial_bytes > 0}
        <p class="model-box-desc">
          Partial download found ({formatBytes(store.selectedCatalogModel.partial_bytes)}) — will resume automatically.
        </p>
      {/if}
      {#if store.activeDownloadForSelected?.state === "error" && store.activeDownloadForSelected.message}
        <p class="queue-error">{store.activeDownloadForSelected.message}</p>
      {/if}
      <div class="model-box-actions">
        <Button class="btn-ink" onclick={() => store.downloadSelectedModel()}>
          Download and load
        </Button>
        {#if store.selectedCatalogModel.partial_bytes && store.selectedCatalogModel.partial_bytes > 0}
          <Button class="btn-link" onclick={() => store.discardPartial(store.selectedCatalogModel!.id)}>
            Discard partial
          </Button>
        {/if}
      </div>
    </div>
  {/if}

  {#if store.modelWarning}
    <p class="queue-error" style="color: var(--warn-ink);">{store.modelWarning}</p>
  {/if}

  <div>
    <Button class="btn-subtle" onclick={onUseAnotherModel}>
      Use another .gguf file…
    </Button>
  </div>

  <Dialog controller={customDialog}>
    <DialogBackdrop />
    <DialogContent keepMounted>
      <DialogTitle>Use a custom .gguf model</DialogTitle>
      <DialogDescription>Enter the full path to a compatible GGUF speech-recognition model on this machine.</DialogDescription>
      <form onsubmit={onSubmitCustomPath} style="display: flex; flex-direction: column; gap: 12px;">
        <Field name="custom_model_path" invalid={customError ? true : undefined}>
          <FieldLabel>Model file path</FieldLabel>
          <Input
            bind:value={customPath}
            placeholder="/path/to/model.gguf"
            onValueChange={() => (customError = "")}
          />
        </Field>
        {#if customError}
          <p class="queue-error">{customError}</p>
        {/if}
        <div class="dialog-actions">
          <DialogClose>Cancel</DialogClose>
          <Button type="submit" class="btn-ink">Use model</Button>
        </div>
      </form>
    </DialogContent>
  </Dialog>
</section>
