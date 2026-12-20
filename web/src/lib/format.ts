const VIDEO_EXTS = new Set([
  ".mp4",
  ".mov",
  ".mkv",
  ".webm",
  ".avi",
  ".m4v",
  ".wmv",
  ".flv",
  ".mpg",
  ".mpeg",
  ".3gp",
  ".ogv",
  ".ts",
  ".mts",
  ".m2ts",
]);

export function extOf(name: string): string {
  const i = name.lastIndexOf(".");
  return i > 0 ? name.slice(i).toLowerCase() : "";
}

export function baseName(path: string): string {
  const parts = String(path).split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

export function isVideoExt(name: string): boolean {
  return VIDEO_EXTS.has(extOf(name));
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[idx]}`;
}

export function formatSpeed(bps: number | null | undefined): string {
  if (bps == null || !Number.isFinite(bps) || bps <= 0) return "";
  return `${formatBytes(bps)}/s`;
}

export function formatSeconds(s: number | null | undefined): string {
  if (s == null || !Number.isFinite(s) || s < 0) return "";
  if (s < 60) return `${s < 10 ? s.toFixed(1) : Math.round(s)}s`;
  const m = Math.floor(s / 60);
  const rest = Math.round(s % 60);
  if (m < 60) return `${m}m ${String(rest).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  const remMin = m % 60;
  return `${h}h ${String(remMin).padStart(2, "0")}m`;
}

export function formatEta(s: number | null | undefined): string {
  if (s == null || !Number.isFinite(s) || s < 0) return "";
  if (s < 1) return "<1s left";
  if (s < 60) return `${Math.ceil(s)}s left`;
  const m = Math.floor(s / 60);
  const rest = Math.ceil(s % 60);
  if (m < 60) return `${m}m ${String(rest).padStart(2, "0")}s left`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m left`;
}

export function formatLogTime(epochSec: number): string {
  const ms = epochSec > 1e12 ? epochSec : epochSec * 1000;
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return "--:--:--";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

interface DropFileSystemEntry {
  name: string;
  isFile: boolean;
  isDirectory: boolean;
  file?: (cb: (f: File) => void, err?: () => void) => void;
  createReader?: () => {
    readEntries: (cb: (batch: DropFileSystemEntry[]) => void, err?: () => void) => void;
  };
}

function walkEntry(entry: DropFileSystemEntry, out: File[]): Promise<void> {
  if (entry.name.startsWith(".")) return Promise.resolve();
  if (entry.isFile && entry.file) {
    return new Promise((resolve) =>
      entry.file!(
        (f) => {
          out.push(f);
          resolve();
        },
        () => resolve(),
      ),
    );
  }
  if (!entry.isDirectory || !entry.createReader) return Promise.resolve();
  const reader = entry.createReader();
  const children: DropFileSystemEntry[] = [];
  return new Promise<void>((resolve) => {
    const next = () => {
      reader.readEntries(
        (batch) => {
          if (!batch.length) {
            resolve();
            return;
          }
          children.push(...batch);
          next();
        },
        () => resolve(),
      );
    };
    next();
  }).then(() => {
    children.sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { numeric: true }),
    );
    return children.reduce(
      (p, child) => p.then(() => walkEntry(child, out)),
      Promise.resolve(),
    );
  });
}

export function filesFromDrop(dt: DataTransfer): Promise<File[]> {
  const items = dt.items ? Array.from(dt.items) : [];
  const entries = items.map((it) => {
    if (it.kind !== "file") return null;
    const withEntry = it as DataTransferItem & {
      webkitGetAsEntry?: () => DropFileSystemEntry | null;
    };
    return withEntry.webkitGetAsEntry ? withEntry.webkitGetAsEntry() : null;
  });
  if (!entries.length || entries.some((e) => !e)) {
    return Promise.resolve(Array.from(dt.files || []));
  }
  const out: File[] = [];
  return entries
    .reduce(
      (p, entry) => p.then(() => walkEntry(entry!, out)),
      Promise.resolve(),
    )
    .then(() => out);
}
