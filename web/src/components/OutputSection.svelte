<script lang="ts">
  import { Button } from "@ui-sdk/svelte/button";
  import { Checkbox, CheckboxGroup, CheckboxIndicator } from "@ui-sdk/svelte/checkbox";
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
  import { getAppStore } from "../lib/store.svelte";
  import type { OutputFormat } from "../lib/types";

  const store = getAppStore();
  const folderDialog = createDialogController();
  let folderDraft = $state("");
  let folderError = $state("");

  const formatOptions: Array<{ value: OutputFormat; label: string }> = [
    { value: "txt", label: ".txt" },
    { value: "srt", label: ".srt" },
    { value: "json", label: ".json" },
  ];

  async function onChangeOutput() {
    const handled = await store.changeOutputDirNative();
    if (!handled) {
      folderDraft = store.outputDir;
      folderError = "";
      void folderDialog.open();
    }
  }

  async function onSubmitFolder(event: SubmitEvent) {
    event.preventDefault();
    const ok = await store.setOutputDir(folderDraft);
    if (ok) {
      folderDialog.close();
    } else {
      folderError = "Please enter a full folder path.";
    }
  }

  function onFormatsChange(next: string[], details: { cancel: () => void }) {
    if (next.length === 0) {
      details.cancel();
      return;
    }
    const valid = next.filter(
      (f): f is OutputFormat => f === "txt" || f === "srt" || f === "json",
    );
    if (valid.length === 0) {
      details.cancel();
      return;
    }
    void store.setFormats(valid);
  }
</script>

<section class="section-card" aria-labelledby="section-output-title">
  <div class="section-head">
    <h2 id="section-output-title" class="section-label">
      <span class="section-num">02</span><span class="section-slash" aria-hidden="true">{" / "}</span>Output
    </h2>
  </div>

  <div class="output-path-row">
    <span class="output-path" title={store.outputDir}>
      {store.outputDir || "—"}
    </span>
    <Button class="btn-subtle" onclick={onChangeOutput}>Change…</Button>
  </div>

  <CheckboxGroup
    aria-label="Output formats"
    value={store.formats}
    onValueChange={onFormatsChange}
  >
    {#each formatOptions as fmt (fmt.value)}
      <label class="format-option">
        <Checkbox value={fmt.value}>
          <CheckboxIndicator aria-hidden="true">✓</CheckboxIndicator>
        </Checkbox>
        <span>{fmt.label}</span>
      </label>
    {/each}
  </CheckboxGroup>

  <Dialog controller={folderDialog}>
    <DialogBackdrop />
    <DialogContent keepMounted>
      <DialogTitle>Choose output folder</DialogTitle>
      <DialogDescription>Enter the full path where transcripts (.txt, .srt, .json) will be saved.</DialogDescription>
      <form onsubmit={onSubmitFolder} style="display: flex; flex-direction: column; gap: 12px;">
        <Field name="output_dir_path" invalid={folderError ? true : undefined}>
          <FieldLabel>Output folder path</FieldLabel>
          <Input
            bind:value={folderDraft}
            placeholder="/path/to/Transcripts"
            onValueChange={() => (folderError = "")}
          />
        </Field>
        {#if folderError}
          <p class="queue-error">{folderError}</p>
        {/if}
        <div class="dialog-actions">
          <DialogClose>Cancel</DialogClose>
          <Button type="submit" class="btn-ink">Save folder</Button>
        </div>
      </form>
    </DialogContent>
  </Dialog>
</section>
