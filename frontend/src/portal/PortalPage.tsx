import { Check, Download, ExternalLink, MessageSquare } from "lucide-react";
import { useState, type FormEvent, type JSX } from "react";
import { Link, useParams, useSearchParams } from "react-router";

import { Icon } from "@/components/icons";
import { LivePreviewPanel } from "@/factory/LivePreviewPanel";
import { formatDateTime, timeAgo } from "@/lib/format";

import {
  eventTitle,
  portalDownloadUrl,
  problem,
  usePortalActions,
  usePortalLivePreview,
  usePortalProject,
  type CustomerEvent,
  type PortalProject,
  type PortalQuestion,
  type PortalRelease,
} from "./api";

import { field, PortalShell } from "./IntakePage";
import { CustomerPayments } from "./Payments";

const button = "rounded-md bg-brand-600 px-3 py-1.5 text-sm font-medium text-on-brand hover:bg-brand-700 disabled:opacity-50";
const plain =
  "rounded-md border border-zinc-300 px-3 py-1.5 text-sm hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-800";
const card = "rounded-xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900";

function Steps({ project }: { project: PortalProject }) {
  if (project.stage === "declined") return null;
  const at = project.steps.findIndex((s) => s.key === project.stage);
  return (
    <ol aria-label="Progress" className="flex flex-wrap items-center gap-2 text-sm">
      {project.steps.map((s, i) => {
        const done = i < at || (s.key === "delivered" && project.stage === "delivered");
        const current = i === at && project.stage !== "delivered";
        return (
          <li key={s.key} className="flex items-center gap-2">
            {i > 0 && <span aria-hidden className="h-px w-4 bg-zinc-300 dark:bg-zinc-700" />}
            <span
              aria-current={current ? "step" : undefined}
              className={`flex items-center gap-1 rounded-full border px-3 py-1 ${
                current
                  ? "border-brand-500 bg-brand-50 font-medium text-brand-700 dark:text-brand-500"
                  : done
                    ? "border-emerald-500 text-emerald-700 dark:text-emerald-400"
                    : "border-zinc-200 text-zinc-400 dark:border-zinc-800"
              }`}
            >
              {done && <Icon icon={Check} size={12} />}
              {s.label}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function Question({ token, q, editable }: { token: string; q: PortalQuestion; editable: boolean }) {
  const { answer } = usePortalActions(token);
  const [text, setText] = useState(q.answer ?? "");
  const [editing, setEditing] = useState(q.status === "open");
  return (
    <li className="py-3">
      <p className="font-medium">{q.question}</p>
      {q.reason && <p className="text-xs text-zinc-500">{q.reason}</p>}
      {editing && editable ? (
        <form
          className="mt-2 space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            answer.mutate({ id: q.id, answer: text }, { onSuccess: () => setEditing(false) });
          }}
        >
          <textarea aria-label={`Answer: ${q.question}`} className={`${field} min-h-16`} value={text} onChange={(e) => setText(e.target.value)} maxLength={4000} required />
          <button className={button} disabled={answer.isPending || !text.trim()}>Save answer</button>
          {answer.error && <p className="text-sm text-rose-600">{problem(answer.error)}</p>}
        </form>
      ) : (
        <div className="mt-1 flex items-start gap-2 text-sm">
          <p className="flex-1 whitespace-pre-wrap text-zinc-700 dark:text-zinc-300">{q.answer}</p>
          {editable && <button className="text-xs text-brand-600 hover:underline" onClick={() => setEditing(true)}>Change</button>}
        </div>
      )}
    </li>
  );
}

/** The brief's outline (headings, lists, tasks) as readable text, not markup. */
export function Outline({ text }: { text: string }) {
  const blocks: JSX.Element[] = [];
  let list: string[] = [];
  const flush = () => {
    if (list.length) blocks.push(<ul key={blocks.length} className="my-1 list-disc space-y-0.5 pl-5">{list.map((l, i) => <li key={i}>{l}</li>)}</ul>);
    list = [];
  };
  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    const item = /^\s*(?:[-*]|\d+\.)\s+(?:\[[ x]\]\s+)?(.*)$/.exec(line);
    if (item) {
      list.push(item[1] ?? "");
      continue;
    }
    flush();
    const head = /^(#{1,4})\s+(.*)$/.exec(line);
    if (head) {
      const size = (head[1] ?? "").length <= 2 ? "mt-4 text-base font-semibold" : "mt-3 text-sm font-semibold";
      blocks.push(<p key={blocks.length} className={size}>{head[2]}</p>);
    } else if (line.trim()) {
      blocks.push(<p key={blocks.length} className="my-1">{line}</p>);
    }
  }
  flush();
  return <div className="text-sm leading-relaxed">{blocks}</div>;
}

function Brief({ token, project }: { token: string; project: PortalProject }) {
  const { signoff } = usePortalActions(token);
  const open = project.questions.filter((q) => q.status === "open").length;
  return (
    <section className={card} aria-labelledby="brief">
      <h2 id="brief" className="text-lg font-semibold">The brief</h2>
      <p className="mb-3 text-sm text-zinc-500">What we plan to build, written from your request. Read it closely: this is what we build and test against.</p>
      <div className="max-h-[32rem] overflow-y-auto rounded-md bg-zinc-50 p-4 dark:bg-zinc-950"><Outline text={project.brief ?? ""} /></div>
      {project.questions.length > 0 && (
        <>
          <h3 className="mt-5 font-semibold">Questions for you</h3>
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {project.questions.map((q) => (
              <Question key={q.id} token={token} q={q} editable={project.can_answer} />
            ))}
          </ul>
        </>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-3">
        {project.brief_signed ? (
          <p className="flex items-center gap-1 text-sm text-emerald-700 dark:text-emerald-400">
            <Icon icon={Check} size={14} /> You signed this brief off {project.signed_at && timeAgo(project.signed_at)}.
          </p>
        ) : project.can_answer ? (
          <>
            <button className={button} disabled={!project.can_sign || signoff.isPending} onClick={() => signoff.mutate()}>
              Sign off the brief
            </button>
            {open > 0 && <span className="text-sm text-zinc-500">Answer the {open === 1 ? "question" : `${open} questions`} first.</span>}
          </>
        ) : null}
        {signoff.error && <p className="text-sm text-rose-600">{problem(signoff.error)}</p>}
      </div>
    </section>
  );
}

/** What holds a release's download back: a payment the customer can make, or one only the team can let go. */
type DownloadWait = "payment" | "team" | null;

export function ReleaseDownload({ token, number, waitsFor }: { token: string; number: number; waitsFor: DownloadWait }) {
  if (waitsFor === null) {
    return (
      <a className={plain} href={portalDownloadUrl(token, number)} rel="noreferrer">
        <Icon icon={Download} size={14} className="mr-1 inline-block align-[-2px]" />Download
      </a>
    );
  }
  // A refunded or ended payment still holds the download, but nothing the customer pays opens it.
  const forTeam = waitsFor === "team";
  return (
    <span
      className={`${plain} cursor-not-allowed opacity-50`}
      title={forTeam ? "The download is on hold for now. The team can open it for you." : "The download opens once the payment is made."}
    >
      <Icon icon={Download} size={14} className="mr-1 inline-block align-[-2px]" />
      {forTeam ? "Download on hold" : "Download after payment"}
    </span>
  );
}

function Release({
  token,
  release,
  latest,
  canChange,
  waitsFor,
}: {
  token: string;
  release: PortalRelease;
  latest: boolean;
  canChange: boolean;
  waitsFor: DownloadWait;
}) {
  const { accept, changes, preview } = usePortalActions(token);
  const [asking, setAsking] = useState(false);
  const [title, setTitle] = useState("");
  const [detail, setDetail] = useState("");
  const send = (e: FormEvent) => {
    e.preventDefault();
    changes.mutate(
      { number: release.number, title, detail },
      {
        onSuccess: () => {
          setAsking(false);
          setTitle("");
          setDetail("");
        },
      },
    );
  };
  return (
    <li className="py-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">Release {release.number}</span>
        <span className="text-xs text-zinc-500" title={formatDateTime(release.created_at)}>{timeAgo(release.created_at)}</span>
        {release.decision === "accepted" && <span className="rounded-full border border-emerald-500 px-2 py-0.5 text-xs text-emerald-700 dark:text-emerald-400">Accepted</span>}
        {release.decision === "changes" && <span className="rounded-full border border-amber-500 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-400">Changes asked</span>}
      </div>
      {release.notes && <p className="mt-1 text-sm whitespace-pre-wrap text-zinc-700 dark:text-zinc-300">{release.notes}</p>}
      {release.requests.length > 0 && (
        <ul className="mt-1 list-disc pl-5 text-sm text-zinc-600 dark:text-zinc-400">
          {release.requests.map((r) => <li key={r.number}>{r.title}</li>)}
        </ul>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {release.preview_kind === "static" && (
          <button
            className={plain}
            disabled={preview.isPending}
            onClick={() => preview.mutate(release.number, { onSuccess: (r) => r.kind === "static" && window.open(r.url, "_blank", "noopener,noreferrer") })}
          >
            <Icon icon={ExternalLink} size={14} className="mr-1 inline-block align-[-2px]" />Try it
          </button>
        )}
        <ReleaseDownload token={token} number={release.number} waitsFor={waitsFor} />
        {latest && release.decision !== "accepted" && (
          <button className={button} disabled={accept.isPending} onClick={() => accept.mutate({ number: release.number, comment: "" })}>
            Accept this release
          </button>
        )}
        {canChange && !asking && <button className={plain} onClick={() => setAsking(true)}>Ask for changes</button>}
      </div>
      {release.preview_kind === "live" && <PortalLivePreview token={token} release={release.number} />}
      {asking && (
        <form onSubmit={send} className="mt-3 space-y-2">
          <input className={field} placeholder="What should change?" aria-label="What should change?" value={title} onChange={(e) => setTitle(e.target.value)} required maxLength={200} />
          <textarea className={`${field} min-h-20`} placeholder="Details (optional)" aria-label="Details" value={detail} onChange={(e) => setDetail(e.target.value)} maxLength={4000} />
          <div className="flex gap-2">
            <button className={button} disabled={changes.isPending || !title.trim()}>Send</button>
            <button type="button" className={plain} onClick={() => setAsking(false)}>Cancel</button>
          </div>
        </form>
      )}
      {[accept.error, changes.error, preview.error].filter(Boolean).map((e, i) => (
        <p key={i} className="mt-2 text-sm text-rose-600">{problem(e)}</p>
      ))}
    </li>
  );
}

function PortalLivePreview({ token, release }: { token: string; release: number }) {
  const live = usePortalLivePreview(token, true);
  const { preview } = usePortalActions(token);
  return (
    <LivePreviewPanel
      release={release}
      preview={live.data}
      onStart={() => preview.mutate(release)}
      busy={preview.isPending}
      error={problem(preview.error)}
      frame={false}
      buttonClass={plain}
      quietClass={plain}
      startLabel="Try it"
    />
  );
}

export function Timeline({ events, viewer }: { events: CustomerEvent[]; viewer: "customer" | "team" }) {
  return (
    <ol className="space-y-3">
      {events.map((e) => {
        const mine = e.author === viewer;
        return (
          <li key={e.id} className={`flex ${mine ? "justify-end" : ""}`}>
            <div
              className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${
                e.kind === "message"
                  ? mine
                    ? "bg-brand-600 text-on-brand"
                    : "bg-zinc-100 dark:bg-zinc-800"
                  : "border border-dashed border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-300"
              }`}
            >
              <p className="text-xs opacity-80">
                {eventTitle(e, viewer)} · <span title={formatDateTime(e.at)}>{timeAgo(e.at)}</span>
              </p>
              {e.body && <p className="mt-0.5 whitespace-pre-wrap">{e.body}</p>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function MessageBox({ onSend, pending, error, label }: { onSend: (body: string, done: () => void) => void; pending: boolean; error: unknown; label: string }) {
  const [text, setText] = useState("");
  return (
    <form
      className="mt-4 flex gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        onSend(text, () => setText(""));
      }}
    >
      <textarea aria-label={label} placeholder={label} className={`${field} min-h-10`} rows={2} value={text} onChange={(e) => setText(e.target.value)} maxLength={4000} />
      <button className={`${button} flex shrink-0 items-center gap-1 self-end whitespace-nowrap`} disabled={pending || !text.trim()}>
        <Icon icon={MessageSquare} size={14} />Send
      </button>
      {!!error && <p className="text-sm text-rose-600">{problem(error)}</p>}
    </form>
  );
}

/** The customer's private project page, reached by the link they were given. */
export function PortalPage() {
  const { token = "" } = useParams();
  const project = usePortalProject(token);
  const { message } = usePortalActions(token);
  const [params] = useSearchParams();
  const returned = params.get("payment");
  const returnedId = params.get("id");

  if (project.isLoading) return <PortalShell><p className="text-sm text-zinc-500">Loading your project…</p></PortalShell>;
  if (!project.data) {
    return (
      <PortalShell>
        <h1 className="text-xl font-semibold">This link is not valid</h1>
        <p className="mt-2 text-sm text-zinc-500">
          It may have been replaced by a newer one. Ask the team to send you a new link, or{" "}
          <Link to="/portal" className="text-brand-600 underline">
            get one by email
          </Link>
          .
        </p>
      </PortalShell>
    );
  }
  const p = project.data;
  const latest = p.releases[0]?.number;
  const back = returnedId ? p.payments.find((x) => x.id === returnedId) : undefined;
  const confirmed = back?.status === "paid" || back?.status === "active";

  return (
    <PortalShell team={p.team}>
      <p className="text-sm text-zinc-500">Project for {p.company ? `${p.name}, ${p.company}` : p.name}</p>
      <h1 className="mb-4 text-2xl font-semibold tracking-tight">{p.title}</h1>
      <Steps project={p} />
      <div className={`mt-4 rounded-lg px-4 py-3 text-sm ${p.stage === "declined" ? "bg-rose-50 text-rose-800 dark:bg-rose-950 dark:text-rose-200" : "bg-brand-50 text-brand-700 dark:text-brand-500"}`} role="status">
        {p.stage_text}
        {p.decline_reason && <p className="mt-1 whitespace-pre-wrap">{p.decline_reason}</p>}
      </div>

      {returned === "paid" && (
        <p role="status" className="mt-3 rounded-lg bg-emerald-50 px-4 py-3 text-sm text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200">
          {confirmed ? "Thank you. Your payment arrived." : "Thank you. Your payment is being confirmed, and this page updates by itself."}
        </p>
      )}

      <div className="mt-6 space-y-6">
        <CustomerPayments token={token} payments={p.payments ?? []} card={card} button={button} plain={plain} />
        {p.live && (
          <section className={card} aria-labelledby="live">
            <h2 id="live" className="text-lg font-semibold">Your app</h2>
            {p.live.url && p.live.simulated ? (
              <p className="mt-1 text-sm text-zinc-500">
                Release {p.live.release_number} is deployed on a demo server, so nothing runs at
                its address yet. The team will share the real address.
              </p>
            ) : p.live.url ? (
              <p className="mt-1 flex flex-wrap items-center gap-2 text-sm">
                <span>
                  Release {p.live.release_number} is live
                  {p.live.live_at ? `, since ${timeAgo(p.live.live_at)}` : ""}.
                </span>
                <a href={p.live.url} target="_blank" rel="noreferrer noopener" className="font-medium text-brand-700 underline dark:text-brand-500">
                  <Icon icon={ExternalLink} size={14} className="mr-1 inline-block align-[-2px]" />
                  {p.live.url.replace(/^https?:\/\//, "")}
                </a>
              </p>
            ) : null}
            {p.live.deploying_release !== null && (
              <p role="status" className="mt-1 text-sm text-zinc-500">
                Release {p.live.deploying_release} is being deployed. This page updates by itself.
              </p>
            )}
          </section>
        )}
        {p.releases.length > 0 && (
          <section className={card} aria-labelledby="releases">
            <h2 id="releases" className="text-lg font-semibold">Releases</h2>
            <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
              {p.releases.map((r) => (
                <Release
                  key={r.number}
                  token={token}
                  release={r}
                  latest={r.number === latest}
                  canChange={p.can_request_changes && r.number === latest}
                  waitsFor={p.delivery_waits_for_team ? "team" : p.delivery_waits_for_payment ? "payment" : null}
                />
              ))}
            </ul>
          </section>
        )}
        {p.brief && <Brief token={token} project={p} />}

        <section className={card} aria-labelledby="conversation">
          <h2 id="conversation" className="mb-3 text-lg font-semibold">Conversation</h2>
          <Timeline events={p.events} viewer="customer" />
          {p.status !== "declined" && (
            <MessageBox label="Write to the team" pending={message.isPending} error={message.error} onSend={(body, done) => message.mutate(body, { onSuccess: done })} />
          )}
        </section>

        {p.request && (
          <details className={card}>
            <summary className="cursor-pointer font-semibold">Your request</summary>
            <div className="mt-3 text-zinc-700 dark:text-zinc-300"><Outline text={p.request} /></div>
          </details>
        )}
      </div>
    </PortalShell>
  );
}
