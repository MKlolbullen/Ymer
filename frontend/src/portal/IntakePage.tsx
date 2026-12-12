import { useQuery } from "@tanstack/react-query";
import { Check, Copy, Send } from "lucide-react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useParams } from "react-router";

import { Icon } from "@/components/icons";
import { useShareOrigin } from "@/lib/shareOrigin";

import { PLATFORM_NAMES, problem, publicApi, type IntakeAnswers, type IntakeForm } from "./api";

export const field =
  "w-full rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm focus:border-brand-500 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900";

const EMPTY: IntakeAnswers = {
  name: "",
  email: "",
  company: "",
  title: "",
  idea: "",
  goals: "",
  audience: "",
  platforms: [],
  timeline: "",
  budget: "",
  website: "",
};

/** The address holds the customer's secret: keep it out of Referer headers and indexes. */
function usePrivateAddress() {
  useEffect(() => {
    const metas = [
      Object.assign(document.createElement("meta"), { name: "referrer", content: "no-referrer" }),
      Object.assign(document.createElement("meta"), { name: "robots", content: "noindex, nofollow" }),
    ];
    metas.forEach((m) => document.head.appendChild(m));
    return () => metas.forEach((m) => m.remove());
  }, []);
}

export function PortalShell({ team, children }: { team?: string; children: ReactNode }) {
  usePrivateAddress();
  return (
    <div className="min-h-full bg-zinc-50 dark:bg-zinc-950">
      <header className="border-b border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900">
        <div className="mx-auto flex max-w-3xl items-center gap-2 px-4 py-3">
          <img src="/favicon.svg" alt="" className="size-6" />
          <span className="font-semibold tracking-tight">{team || "Ymer"}</span>
        </div>
      </header>
      <main className="mx-auto max-w-3xl px-4 py-8">{children}</main>
    </div>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block space-y-1">
      <span className="text-sm font-medium">{label}</span>
      {hint && <span className="block text-xs text-zinc-500">{hint}</span>}
      {children}
    </label>
  );
}

export function CopyLink({ url }: { url: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex gap-2">
      <input readOnly value={url} aria-label="Private link" className={`${field} font-mono text-xs`} onFocus={(e) => e.currentTarget.select()} />
      <button
        type="button"
        onClick={() => {
          void navigator.clipboard?.writeText(url).then(() => setCopied(true));
        }}
        className="flex shrink-0 items-center gap-1 rounded-md border border-zinc-300 px-3 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
      >
        <Icon icon={copied ? Check : Copy} size={14} /> {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

/**
 * A full link for someone else to open, from a path the API answered. In the phone apps
 * the address in front of it is the Ymer server's, not this page's (see useShareOrigin).
 */
export function ShareLink({ path }: { path: string }) {
  const origin = useShareOrigin();
  if (origin) return <CopyLink url={origin + path} />;
  if (origin === null) return null;
  return (
    <p className="text-xs text-zinc-500">
      The app could not find its server's address. The link is that address followed by{" "}
      <code className="font-mono break-all select-all">{path}</code>
    </p>
  );
}

/** The public form where a customer sends in an idea. */
export function IntakePage() {
  const { token = "" } = useParams();
  const form = useQuery({
    queryKey: ["intake", token],
    queryFn: () => publicApi<IntakeForm>(`/intake/${token}`),
    retry: false,
  });
  const [answers, setAnswers] = useState<IntakeAnswers>(EMPTY);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null | undefined>(undefined);
  const set = (key: keyof IntakeAnswers) => (e: { target: { value: string } }) => setAnswers((a) => ({ ...a, [key]: e.target.value }));

  if (form.isLoading) return <PortalShell><p className="text-sm text-zinc-500">Loading…</p></PortalShell>;
  if (!form.data) {
    return (
      <PortalShell>
        <h1 className="text-xl font-semibold">This form is not available</h1>
        <p className="mt-2 text-sm text-zinc-500">The link may be old, or the team has closed the form for now.</p>
      </PortalShell>
    );
  }
  const info = form.data;

  if (done !== undefined) {
    return (
      <PortalShell team={info.team}>
        <div className="rounded-xl border border-zinc-200 bg-white p-6 dark:border-zinc-800 dark:bg-zinc-900">
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <Icon icon={Check} className="text-emerald-600" /> Thank you, we have your idea
          </h1>
          <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-300">
            {info.team} will look at it and get back to you on your project page. Follow the brief, answer questions,
            try each release and ask for changes there.
          </p>
          {done && (
            <>
              <p className="mt-5 text-sm font-medium">Your private project link</p>
              <p className="mb-2 text-xs text-zinc-500">
                Keep it safe: anyone with this link can see and act on your project.{" "}
                {info.emails ? `We also emailed it to ${answers.email.trim()}.` : "It is shown only once."}
              </p>
              <ShareLink path={done} />
              <Link to={done} className="mt-4 inline-block rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-on-brand hover:bg-brand-700">
                Open your project page
              </Link>
            </>
          )}
        </div>
      </PortalShell>
    );
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await publicApi<{ path: string | null }>(`/intake/${token}`, { method: "POST", json: answers });
      setDone(r.path);
    } catch (err) {
      setError(problem(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <PortalShell team={info.team}>
      <h1 className="text-2xl font-semibold tracking-tight">{info.title}</h1>
      {info.intro && <p className="mt-2 whitespace-pre-wrap text-zinc-600 dark:text-zinc-300">{info.intro}</p>}
      <form onSubmit={submit} className="mt-8 space-y-6">
        <fieldset className="space-y-4 rounded-xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
          <legend className="px-1 text-sm font-semibold">About you</legend>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Your name">
              <input className={field} value={answers.name} onChange={set("name")} required maxLength={200} autoComplete="name" />
            </Field>
            <Field label="Email">
              <input className={field} type="email" value={answers.email} onChange={set("email")} required maxLength={320} autoComplete="email" />
            </Field>
          </div>
          <Field label="Company (optional)">
            <input className={field} value={answers.company} onChange={set("company")} maxLength={200} autoComplete="organization" />
          </Field>
        </fieldset>

        <fieldset className="space-y-4 rounded-xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
          <legend className="px-1 text-sm font-semibold">Your idea</legend>
          <Field label="Give it a name">
            <input className={field} value={answers.title} onChange={set("title")} required maxLength={200} placeholder="For example: Booking app for our boat tours" />
          </Field>
          <Field label="Describe it" hint="What should it do? Is it new, or a new take on something that exists? A few paragraphs are plenty.">
            <textarea className={`${field} min-h-40`} value={answers.idea} onChange={set("idea")} required minLength={20} maxLength={20000} />
          </Field>
          <Field label="What should it achieve? (optional)">
            <textarea className={`${field} min-h-20`} value={answers.goals} onChange={set("goals")} maxLength={4000} />
          </Field>
          <Field label="Who will use it? (optional)">
            <textarea className={`${field} min-h-20`} value={answers.audience} onChange={set("audience")} maxLength={4000} />
          </Field>
          <div>
            <p className="text-sm font-medium">Where should it run?</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {info.platforms.map((p) => {
                const on = answers.platforms.includes(p);
                return (
                  <label
                    key={p}
                    className={`cursor-pointer rounded-full border px-3 py-1 text-sm ${
                      on ? "border-brand-500 bg-brand-50 text-brand-700 dark:text-brand-500" : "border-zinc-300 dark:border-zinc-700"
                    }`}
                  >
                    <input
                      type="checkbox"
                      className="sr-only"
                      checked={on}
                      onChange={() =>
                        setAnswers((a) => ({ ...a, platforms: on ? a.platforms.filter((x) => x !== p) : [...a.platforms, p] }))
                      }
                    />
                    {PLATFORM_NAMES[p] ?? p}
                  </label>
                );
              })}
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Timeline (optional)">
              <input className={field} value={answers.timeline} onChange={set("timeline")} maxLength={500} placeholder="For example: before June" />
            </Field>
            <Field label="Budget (optional)">
              <input className={field} value={answers.budget} onChange={set("budget")} maxLength={500} />
            </Field>
          </div>
          {/* Hidden from people; bots fill it in and give themselves away. */}
          <div aria-hidden className="absolute -left-[9999px]">
            <label>
              Website
              <input tabIndex={-1} autoComplete="off" value={answers.website} onChange={set("website")} />
            </label>
          </div>
        </fieldset>

        {error && <p role="alert" className="text-sm text-rose-600">{error}</p>}
        <button type="submit" disabled={busy} className="flex items-center gap-2 rounded-md bg-brand-600 px-5 py-2 text-sm font-medium text-on-brand hover:bg-brand-700 disabled:opacity-60">
          <Icon icon={Send} size={14} /> {busy ? "Sending…" : "Send my idea"}
        </button>
      </form>
    </PortalShell>
  );
}
