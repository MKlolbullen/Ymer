import { Check, Mail } from "lucide-react";
import { useState, type FormEvent } from "react";

import { Icon } from "@/components/icons";

import { problem, requestLostLink } from "./api";
import { field, PortalShell } from "./IntakePage";

/** For a customer who lost their private link: new links arrive by email, to the address
 * the request was sent in from. The answer never says whether there were any. */
export function LostLinkPage() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await requestLostLink(email.trim());
      setSent(true);
    } catch (err) {
      setError(problem(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <PortalShell>
      <h1 className="text-2xl font-semibold tracking-tight">Get a new link to your project</h1>
      {sent ? (
        <div className="mt-6 rounded-xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
          <p className="flex items-center gap-2 font-medium">
            <Icon icon={Check} className="text-emerald-600" /> Check your inbox
          </p>
          <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-300">
            If you sent a request from {email.trim()}, a new private link to each of your projects is on its way. Earlier links no longer work.
          </p>
        </div>
      ) : (
        <form onSubmit={submit} className="mt-6 space-y-4 rounded-xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
          <p className="text-sm text-zinc-600 dark:text-zinc-300">
            Enter the email address you sent your request from. We email you a new private link to each project, and the old links stop
            working.
          </p>
          <label className="block space-y-1">
            <span className="text-sm font-medium">Email</span>
            <input className={field} type="email" value={email} onChange={(e) => setEmail(e.target.value)} required maxLength={320} autoComplete="email" />
          </label>
          <button
            className="inline-flex items-center gap-2 rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-on-brand hover:bg-brand-700 disabled:opacity-50"
            disabled={busy || !email.trim()}
          >
            <Icon icon={Mail} size={14} /> Email me a new link
          </button>
          {error && <p className="text-sm text-rose-600">{error}</p>}
        </form>
      )}
    </PortalShell>
  );
}
