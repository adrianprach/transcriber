<script lang="ts">
  import { Button } from "@ui-sdk/svelte/button";
  import { Progress, ProgressIndicator, ProgressTrack } from "@ui-sdk/svelte/progress";
  import { baseName, formatSeconds, isVideoExt } from "../lib/format";
  import { getAppStore } from "../lib/store.svelte";
  import type { JobRecord, StagedEntry } from "../lib/types";

  const store = getAppStore();
  const totalCount = $derived(store.staged.length + store.jobs.length);

  function jobStatusLabel(job: JobRecord): string {
    const elapsed = job.elapsed_s != null && job.elapsed_s > 0 ? ` · ${formatSeconds(job.elapsed_s)}` : "";
    switch (job.state) {
      case "queued":
        return "queued";
      case "loading_model":
        return "loading model…";
      case "decoding":
        return `decoding…${elapsed}`;
      case "transcribing":
        return `${Math.round((job.progress ?? 0) * 100)}%${elapsed}`;
      case "writing":
        return `writing…${elapsed}`;
      case "done":
        return `done${elapsed}`;
      case "cancelled":
        return "cancelled";
      case "error":
        return "error";
    }
  }

  function stagedStatusLabel(entry: StagedEntry): string {
    switch (entry.phase) {
      case "uploading":
        return `uploading ${Math.round(entry.progress * 100)}%`;
      case "ready":
        return "ready";
      case "submitting":
        return "queueing…";
      case "failed":
        return "upload failed";
    }
  }
</script>

<section aria-label="Transcription queue">
  <div class="panel-head">
    <h2 class="section-label">
      <span class="section-num">03</span><span class="section-slash" aria-hidden="true">{" / "}</span>Queue
      <span class="panel-count">{totalCount}</span>
    </h2>
    {#if store.hasFinishedJobs}
      <Button class="btn-link" onclick={() => store.clearFinishedJobs()}>
        Clear finished
      </Button>
    {/if}
  </div>

  {#if totalCount === 0}
    <p class="queue-empty">No files queued yet. Drop recordings above or click Browse files.</p>
  {:else}
    <ul class="queue-list">
      {#each store.staged as entry (entry.key)}
        <li class="queue-row">
          <div class="queue-row-top">
            <div class="queue-name-wrap">
              <span class="queue-name" title={entry.name}>{entry.name}</span>
              <span class="media-tag">{isVideoExt(entry.name) ? "VIDEO" : "AUDIO"}</span>
            </div>
            <div class="queue-meta">
              <span
                class={["queue-status", { "is-error": entry.phase === "failed" }]}
              >
                {stagedStatusLabel(entry)}
              </span>
              {#if entry.phase !== "submitting"}
                <Button
                  class="btn-link"
                  aria-label={`Remove ${entry.name}`}
                  onclick={() => store.removeStaged(entry.key)}
                >
                  Remove
                </Button>
              {/if}
            </div>
          </div>
          <div class={{ "progress-error": entry.phase === "failed" }}>
            <Progress
              aria-label={`Upload progress for ${entry.name}`}
              value={entry.phase === "ready" ? 100 : Math.round(entry.progress * 100)}
            >
              <ProgressTrack>
                <ProgressIndicator />
              </ProgressTrack>
            </Progress>
          </div>
          {#if entry.error}
            <p class="queue-error">{entry.error}</p>
          {/if}
        </li>
      {/each}

      {#each store.jobs as job (job.id)}
        <li class="queue-row">
          <div class="queue-row-top">
            <div class="queue-name-wrap">
              <span class="queue-name" title={job.name}>{job.name}</span>
              <span class="media-tag">{isVideoExt(job.name) ? "VIDEO" : "AUDIO"}</span>
            </div>
            <div class="queue-meta">
              <span
                class={[
                  "queue-status",
                  {
                    "is-done": job.state === "done",
                    "is-error": job.state === "error",
                  },
                ]}
              >
                {jobStatusLabel(job)}
              </span>
              {#if job.state === "queued"}
                <Button
                  class="btn-link"
                  aria-label={`Cancel ${job.name}`}
                  onclick={() => store.cancelJob(job.id)}
                >
                  Cancel
                </Button>
              {:else if job.state === "done" && job.outputs && job.outputs.length > 0}
                <Button
                  class="btn-link"
                  aria-label={`Open ${job.name}`}
                  onclick={() => store.openPath(job.outputs![0])}
                >
                  Open <span class="arrow" aria-hidden="true">→</span>
                </Button>
              {/if}
            </div>
          </div>
          <div
            class={{
              "progress-done": job.state === "done",
              "progress-error": job.state === "error",
            }}
          >
            <Progress
              aria-label={`Transcription progress for ${job.name}`}
              value={
                job.state === "loading_model" || job.state === "decoding"
                  ? null
                  : job.state === "done"
                    ? 100
                    : Math.round((job.progress ?? 0) * 100)
              }
            >
              <ProgressTrack>
                <ProgressIndicator />
              </ProgressTrack>
            </Progress>
          </div>
          {#if job.state === "error" && job.message}
            <p class="queue-error">{job.message}</p>
          {:else if job.state === "done" && job.outputs && job.outputs.length > 0}
            <p class="queue-outputs">{job.outputs.map(baseName).join(" · ")}</p>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
</section>
