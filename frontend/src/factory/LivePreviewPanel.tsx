/**
 * A live preview of a server app's release: start it, follow it while its container is
 * built and started, then show it in a frame (or a new tab) at its own address. Used on
 * the factory page and in the customer portal.
 */
import { ExternalLink, LoaderCircle } from "lucide-react";

import { Icon } from "@/components/icons";
import { timeAgo } from "@/lib/format";

import { previewStarting, type LivePreview } from "./api";

const STEPS: Record<string, string> = {
  queued: "Waiting for a worker to start it…",
  building: "Building the app's container. The first time can take a few minutes…",
  starting: "Starting the app and waiting for it to answer…",
};

const REASONS: Record<string, string> = {
  idle: "it stopped after a while without visits",
  "time limit": "it reached its time limit",
  replaced: "a newer release took its place",
  "server limit": "the server was running too many previews",
  stopped: "someone stopped it",
  exited: "the app stopped by itself",
};

type Props = {
  release: number;
  preview: LivePreview | null | undefined;
  /** Start (or reuse) the preview of this release. */
  onStart: () => void;
  onStop?: () => void;
  busy: boolean;
  error?: string | null;
  /** Show the frame (the team page); the portal opens a new tab instead. */
  frame?: boolean;
  buttonClass: string;
  quietClass: string;
  /** What the start button says. */
  startLabel?: string;
};

export function LivePreviewPanel({
  release,
  preview,
  onStart,
  onStop,
  busy,
  error,
  frame = true,
  buttonClass,
  quietClass,
  startLabel = "Preview the app",
}: Props) {
  const mine = preview && preview.release_number === release ? preview : null;
  const other = preview && preview.release_number !== release && (preview.status === "running" || previewStarting(preview));

  const start = (
    <button onClick={onStart} disabled={busy} className={buttonClass}>
      {busy ? "Starting…" : startLabel}
    </button>
  );

  let body;
  if (mine && previewStarting(mine)) {
    body = (
      <p role="status" className="flex items-center gap-2 text-sm text-zinc-600 dark:text-zinc-300">
        <Icon icon={LoaderCircle} size={16} className="animate-spin" />
        {STEPS[mine.status]}
      </p>
    );
  } else if (mine && mine.status === "running" && mine.url) {
    body = (
      <div className={frame ? "overflow-hidden rounded-lg border border-zinc-200 dark:border-zinc-800" : ""}>
        <div
          className={
            frame
              ? "flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 bg-zinc-50 px-3 py-1.5 text-xs dark:border-zinc-800 dark:bg-zinc-900"
              : "flex flex-wrap items-center gap-2 text-sm"
          }
        >
          <span className="text-zinc-500">
            {mine.simulated
              ? "Demo preview: this server does not run apps for real."
              : `Release ${release} is running at its own address. It stops after a while without visits.`}
          </span>
          <span className="flex shrink-0 gap-1">
            <a href={mine.url} target="_blank" rel="noreferrer noopener" className={frame ? quietClass : buttonClass}>
              <Icon icon={ExternalLink} size={14} className="mr-1 inline-block align-[-2px]" />
              {frame ? "Open in a new tab" : "Open the app"}
            </a>
            {onStop && (
              <button onClick={onStop} disabled={busy} className={quietClass}>
                Stop
              </button>
            )}
          </span>
        </div>
        {frame && (
          <iframe
            title={`Live preview of release ${release}`}
            src={mine.url}
            // Its own origin, not Ymer's: it may keep its own cookies and storage.
            sandbox="allow-scripts allow-forms allow-modals allow-same-origin allow-popups allow-downloads"
            referrerPolicy="no-referrer"
            className="h-[32rem] w-full bg-white"
          />
        )}
      </div>
    );
  } else {
    body = (
      <div className="space-y-2">
        {mine?.status === "failed" && (
          <div role="alert" className="text-sm text-rose-600">
            <p>{mine.error ?? "The preview could not start."}</p>
            {mine.log && (
              <details className="mt-1">
                <summary className="cursor-pointer text-xs text-zinc-500">Output</summary>
                <pre className="mt-1 max-h-64 overflow-auto rounded bg-zinc-950 p-2 text-xs whitespace-pre-wrap text-zinc-100">{mine.log}</pre>
              </details>
            )}
          </div>
        )}
        {mine?.status === "stopped" && mine.stopped_at && (
          <p className="text-sm text-zinc-500">
            The last preview stopped {timeAgo(mine.stopped_at)}
            {mine.stop_reason && REASONS[mine.stop_reason] ? `: ${REASONS[mine.stop_reason]}.` : "."}
          </p>
        )}
        {other && (
          <p className="text-sm text-zinc-500">
            Release {preview!.release_number} is {preview!.status === "running" ? "in the preview now" : "starting"}. Starting this one replaces it.
          </p>
        )}
        {start}
      </div>
    );
  }
  return (
    <div className="mt-4 space-y-2">
      {body}
      {error && (
        <p role="alert" className="text-sm text-rose-600">
          {error}
        </p>
      )}
    </div>
  );
}
