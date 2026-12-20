<script lang="ts">
  import { Button } from "@ui-sdk/svelte/button";
  import { filesFromDrop } from "../lib/format";
  import { getAppStore } from "../lib/store.svelte";

  const store = getAppStore();
  let dragDepth = $state(0);
  let fileInput: HTMLInputElement | undefined = $state();

  const isOver = $derived(dragDepth > 0);
  const acceptAttr = $derived(
    store.mediaExts.size > 0 ? Array.from(store.mediaExts).join(",") : "audio/*,video/*",
  );

  function onDragEnter(event: DragEvent) {
    event.preventDefault();
    dragDepth += 1;
  }

  function onDragOver(event: DragEvent) {
    event.preventDefault();
    if (event.dataTransfer) {
      event.dataTransfer.dropEffect = "copy";
    }
  }

  function onDragLeave(event: DragEvent) {
    event.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
  }

  async function onDrop(event: DragEvent) {
    event.preventDefault();
    dragDepth = 0;
    if (!event.dataTransfer) return;
    const files = await filesFromDrop(event.dataTransfer);
    if (files.length > 0) {
      store.stageDroppedFiles(files);
    }
  }

  async function onBrowse() {
    const handled = await store.browseFilesNative();
    if (!handled) {
      fileInput?.click();
    }
  }

  function onFileInputChange(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    if (input.files && input.files.length > 0) {
      store.stageDroppedFiles(Array.from(input.files));
    }
    input.value = "";
  }
</script>

<section
  class={["dropzone", { "is-over": isOver }]}
  aria-label="Add audio or video files"
  ondragenter={onDragEnter}
  ondragover={onDragOver}
  ondragleave={onDragLeave}
  ondrop={onDrop}
>
  <h2 class="dropzone-heading">Drop audio or video here</h2>
  <p class="dropzone-formats">
    .mp3 · .wav · .m4a · .flac · .opus · .ogg · .aac · .mp4 · .mov · .mkv · .webm
  </p>
  <div class="dropzone-actions">
    <Button onclick={onBrowse}>Browse files…</Button>
    <p class="dropzone-note">
      {store.nativeDialogs
        ? "Browse passes local paths directly. Dropped files are transcribed via temp upload."
        : "Files stay on 127.0.0.1 and temp copies are deleted after transcription."}
    </p>
  </div>
  <input
    bind:this={fileInput}
    type="file"
    multiple
    accept={acceptAttr}
    class="sr-only"
    tabindex="-1"
    aria-hidden="true"
    onchange={onFileInputChange}
  />
</section>
