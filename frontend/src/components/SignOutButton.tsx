import { useState } from "react";

import { ApiError } from "@/lib/api";
import { logout, retryOfflineCleanup, useOfflineCleanupError } from "@/lib/auth";
import { getSession } from "@/lib/session";

export function SignOutButton({ online, pendingCount }: { online: boolean; pendingCount: number }) {
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const signOut = async () => {
    if (signingOut) return;
    if (
      pendingCount &&
      !window.confirm(
        `${pendingCount === 1 ? "1 page has" : `${pendingCount} pages have`} offline edits that have not synced yet. Signing out deletes them. Sign out anyway?`,
      )
    ) return;

    setSigningOut(true);
    setError(null);
    try {
      await logout();
    } catch (cause) {
      // Do not show arbitrary server messages or claim that httpOnly cookies were cleared.
      setError(!getSession()
        ? "Signed out, but device cleanup did not finish. Clear this site's data before sharing this device."
        : cause instanceof ApiError && cause.status === 403
          ? "Sign-out failed. You are still signed in. Reload this page, then try signing out again."
          : "Sign-out failed. You are still signed in. Check your connection and try again.");
    } finally {
      setSigningOut(false);
    }
  };

  return (
    <div className="text-right">
      <button
        onClick={() => void signOut()}
        disabled={!online || signingOut}
        title={online ? undefined : "Reconnect to sign out"}
        className="text-xs text-zinc-500 hover:text-zinc-900 disabled:opacity-50 dark:hover:text-white"
      >
        {signingOut ? "Signing out…" : "Sign out"}
      </button>
      {error && <p role="alert" className="mt-1 text-xs text-red-700 dark:text-red-300">{error}</p>}
    </div>
  );
}

/** Kept outside authenticated routes so server sign-out cannot hide cleanup failures. */
export function OfflineCleanupWarning() {
  const error = useOfflineCleanupError();
  const [retrying, setRetrying] = useState(false);
  if (!error) return null;
  const retry = async () => {
    setRetrying(true);
    try {
      await retryOfflineCleanup();
    } catch {
      // The shared warning is updated with the safe cleanup error.
    } finally {
      setRetrying(false);
    }
  };
  return (
    <div role="alert" className="border-b border-red-300 bg-red-50 p-3 text-sm text-red-900 dark:bg-red-950 dark:text-red-100">
      <p>Device cleanup did not finish. {error}</p>
      <button className="mt-1 underline disabled:opacity-50" disabled={retrying} onClick={() => void retry()}>
        {retrying ? "Retrying cleanup…" : "Retry device cleanup"}
      </button>
    </div>
  );
}
