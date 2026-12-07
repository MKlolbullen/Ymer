import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Pencil, Plus, Search, Sparkles, X } from "lucide-react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import { Icon, PageIcon } from "@/components/icons";
import { useWorkspaceLayout } from "@/pages/workspace";
import { ApiError } from "@/lib/api";
import { usePages } from "@/lib/queries";
import { useOnline } from "@/offline/connectivity";

import {
  splitCitations,
  useAiStatus,
  useAsk,
  useConversation,
  useConversations,
  useDeleteConversation,
  useRenameConversation,
  useAskSettings,
  type AskOptions,
  type SavedProvider,
  type AiMessage,
  type Source,
} from "./api";
import { DemoNote } from "./AssistMenu";

function sourcePath(workspaceId: string, s: Source) {
  const base = `/w/${workspaceId}/p/${s.page_id}`;
  return s.row_id ? `${base}?row=${s.row_id}` : base;
}

function Cited({ text, sources, workspaceId }: { text: string; sources: Source[]; workspaceId: string }) {
  return (
    <>
      {splitCitations(text).map((part, i) => {
        if (typeof part === "string") return <span key={i}>{part}</span>;
        const source = sources.find((s) => s.n === part);
        if (!source) return <span key={i}>[{part}]</span>;
        return (
          <Link
            key={i}
            to={sourcePath(workspaceId, source)}
            title={source.title}
            className="mx-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded bg-brand-50 px-1 align-super text-[0.65rem] font-semibold text-brand-700 no-underline hover:bg-brand-500 hover:text-on-brand dark:bg-zinc-800 dark:text-brand-500"
          >
            {part}
          </Link>
        );
      })}
    </>
  );
}

/** An answer: paragraphs and "- " lists, with [n] citations linked to their sources. */
function Answer({ message, workspaceId }: { message: AiMessage; workspaceId: string }) {
  const blocks: ReactNode[] = [];
  let items: string[] = [];
  const flush = () => {
    if (!items.length) return;
    blocks.push(
      <ul key={blocks.length} className="list-disc space-y-1 pl-5">
        {items.map((item, i) => (
          <li key={i}>
            <Cited text={item} sources={message.sources} workspaceId={workspaceId} />
          </li>
        ))}
      </ul>,
    );
    items = [];
  };
  for (const line of message.content.split("\n")) {
    const bullet = /^\s*[-*•]\s+(.*)$/.exec(line);
    if (bullet) items.push(bullet[1] ?? "");
    else {
      flush();
      if (line.trim())
        blocks.push(
          <p key={blocks.length}>
            <Cited text={line} sources={message.sources} workspaceId={workspaceId} />
          </p>,
        );
    }
  }
  flush();
  const cited = new Set(splitCitations(message.content).filter((p) => typeof p === "number"));
  const shown = message.sources.filter((s) => cited.has(s.n));
  return (
    <div className="space-y-3">
      <div className="space-y-2 leading-7">{blocks}</div>
      {shown.length > 0 && (
        <ol className="grid gap-2 sm:grid-cols-2" aria-label="Sources">
          {shown.map((s) => (
            <li key={s.n}>
              <Link
                to={sourcePath(workspaceId, s)}
                className="flex h-full flex-col gap-1 rounded-lg border border-zinc-200 p-2.5 text-sm hover:border-brand-500 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-900"
              >
                <span className="flex items-center gap-1.5 font-medium">
                  <span className="rounded bg-zinc-100 px-1 text-xs text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{s.n}</span>
                  <PageIcon type={s.type} className="text-zinc-500" />
                  <span className="truncate">{s.title || "Untitled"}</span>
                </span>
                <span className="line-clamp-2 text-xs text-zinc-500">{s.snippet}</span>
              </Link>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

/** Workspace Q&A: ask questions, get answers drawn from pages you can see. */
export function AskPage() {
  const { workspace, setHeader } = useWorkspaceLayout();
  const { conversationId = null } = useParams();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const status = useAiStatus();
  const [historySearch, setHistorySearch] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const list = useConversations(workspace.id, historySearch.trim());
  const thread = useConversation(workspace.id, conversationId);
  const ask = useAsk(workspace.id);
  const removal = useDeleteConversation(workspace.id);
  const rename = useRenameConversation(workspace.id);
  const settings = useAskSettings();
  const pages = usePages(workspace.id);
  const online = useOnline();
  const [provider, setProvider] = useState<SavedProvider | "server" | "">("");
  const [localProvider, setLocalProvider] = useState("");
  const [model, setModel] = useState("");
  const [context, setContext] = useState<string[]>([]);
  const [contextSearch, setContextSearch] = useState("");
  const [contextOpen, setContextOpen] = useState(false);
  const [usedModel, setUsedModel] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [question, setQuestion] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const asked = useRef(false);

  useEffect(() => {
    setHeader(<h1 className="flex items-center gap-1.5 text-sm font-medium"><Icon icon={Sparkles} className="text-brand-600 dark:text-brand-500" /> Ask AI</h1>);
    return () => setHeader(null);
  }, [setHeader]);

  const send = (text: string) => {
    const q = text.trim();
    if (!q || ask.isPending || !online || (conversationId && (!thread.data || thread.isError))) return;
    const options: AskOptions = {
      ...(localProvider ? { local_provider_id: localProvider } : provider ? { provider } : {}),
      ...(!localProvider && provider && provider !== "server" && model.trim() ? { model: model.trim() } : {}),
      ...(context.length ? { context_page_ids: context } : {}),
    };
    setPending(q);
    setQuestion("");
    ask.mutate(
      { question: q, conversation_id: conversationId, ...options },
      {
        onSuccess: (result) => {
          setUsedModel(`${result.provider} / ${result.model}${result.demo ? " (demo)" : ""}`);
          if (result.conversation.id !== conversationId) navigate(`/w/${workspace.id}/ask/${result.conversation.id}`);
        },
        onError: () => setQuestion((current) => current || q),
        onSettled: () => setPending(null),
      },
    );
  };

  // "Ask AI" from the search dialog arrives as ?q=.
  useEffect(() => {
    const q = params.get("q");
    if (q && !asked.current && status.data?.enabled && online && !ask.isPending && (!conversationId || thread.data)) {
      asked.current = true;
      setParams({}, { replace: true });
      send(q);
    }
  });

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [thread.data, pending]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    send(question);
  };

  if (status.data && !status.data.enabled) {
    return <p className="text-sm text-zinc-500">AI is turned off on this server.</p>;
  }

  const messages = conversationId ? (thread.data?.messages ?? []) : [];
  return (
    <div className="mx-auto flex h-full max-w-6xl gap-6">
      <aside className={`${historyOpen ? "flex" : "hidden"} w-full shrink-0 flex-col gap-1 lg:flex lg:w-64`} aria-label="Conversations">
        <button type="button" className="mb-1 text-left text-sm underline lg:hidden" onClick={() => setHistoryOpen(false)}>Back to chat</button>
        <label className="flex items-center gap-1 rounded-md border border-zinc-300 px-2 py-1 dark:border-zinc-700">
          <Icon icon={Search} size={14} />
          <input aria-label="Search conversations" placeholder="Search conversations" value={historySearch} maxLength={200} onChange={(e) => setHistorySearch(e.target.value)} className="min-w-0 flex-1 bg-transparent text-sm outline-none" />
        </label>
        {list.isError && <p role="alert" className="text-xs text-rose-600">Could not load history. <button className="underline" onClick={() => void list.refetch()}>Retry</button></p>}
        {list.isLoading && <p className="text-xs text-zinc-500">Loading conversations…</p>}
        <button
          disabled={ask.isPending} onClick={() => { setHistoryOpen(false); setQuestion(""); setUsedModel(""); ask.reset(); navigate(`/w/${workspace.id}/ask`); }}
          className="mb-2 rounded-md border border-zinc-300 px-3 py-1.5 text-left text-sm font-medium hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-900"
        >
          <Icon icon={Plus} size={14} className="mr-1 inline-block align-[-2px]" />New question
        </button>
        {(list.data ?? []).map((c) => (
          <div key={c.id} className="group flex flex-wrap items-center">
            {renaming === c.id ? <form className="flex w-full gap-1" onSubmit={(e) => { e.preventDefault(); rename.mutate({ id: c.id, title: title.trim() }, { onSuccess: () => setRenaming(null) }); }}>
              <input aria-label="Conversation title" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} className="min-w-0 flex-1 rounded border bg-transparent px-1 text-sm" />
              <button type="submit" disabled={!title.trim() || rename.isPending}>Save</button>
              <button type="button" onClick={() => setRenaming(null)}>Cancel</button>
            </form> : <><Link
              to={`/w/${workspace.id}/ask/${c.id}`}
              onClick={(e) => { if (ask.isPending) { e.preventDefault(); return; } setHistoryOpen(false); setQuestion(""); setUsedModel(""); ask.reset(); }}
              className={`min-w-0 flex-1 truncate rounded-md px-2 py-1 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-900 ${
                c.id === conversationId ? "bg-zinc-100 font-medium dark:bg-zinc-900" : "text-zinc-600 dark:text-zinc-400"
              }`}
            >
              {c.title || "Untitled"}
            </Link>
            <button type="button" disabled={!online || ask.isPending} aria-label={`Rename “${c.title}”`} onClick={() => { setRenaming(c.id); setTitle(c.title); }} className="p-1 text-zinc-500 hover:text-brand-600"><Icon icon={Pencil} size={14} /></button>
            <button
              disabled={!online || ask.isPending || removal.isPending}
              aria-label={`Delete “${c.title}”`}
              onClick={() => {
                if (!window.confirm("Delete this conversation?")) return;
                removal.mutate(c.id, { onSuccess: () => { if (c.id === conversationId) navigate(`/w/${workspace.id}/ask`); } });
              }}
              className="px-1.5 text-zinc-400 hover:text-rose-600"
            >
              <Icon icon={X} size={14} />
            </button></>}
          </div>
        ))}
        {(rename.isError || removal.isError) && <p role="alert" className="text-xs text-rose-600">Could not update conversation history.</p>}
      </aside>

      <section className={`${historyOpen ? "hidden" : "flex"} min-w-0 flex-1 flex-col lg:flex`}>
        <button type="button" className="mb-3 self-start rounded border px-3 py-1 text-sm lg:hidden" onClick={() => setHistoryOpen(true)}>Conversations</button>
        {conversationId && thread.isError && <p role="alert" className="text-sm text-rose-600">Could not load this conversation. <button className="underline" onClick={() => void thread.refetch()}>Retry</button></p>}
        <div className="flex-1 space-y-6 pb-4">
          {!messages.length && !pending && (
            <div className="mx-auto max-w-xl pt-10 text-center">
              <span className="inline-flex size-12 items-center justify-center rounded-2xl bg-brand-50 text-brand-600 dark:bg-zinc-800 dark:text-brand-500">
                <Icon icon={Sparkles} size={24} />
              </span>
              <h2 className="mt-2 text-xl font-semibold tracking-tight">Ask your workspace</h2>
              <p className="mt-2 text-sm text-zinc-500">
                Answers are drawn only from pages and database rows you can open, with links to where each fact comes
                from. Your conversations are private to you.
              </p>
            </div>
          )}
          {messages.map((m) =>
            m.role === "user" ? (
              <div key={m.id} className="flex justify-end">
                <p className="max-w-[80%] rounded-2xl rounded-br-sm bg-brand-600 px-4 py-2 text-sm text-on-brand">{m.content}</p>
              </div>
            ) : (
              <div key={m.id} className="max-w-3xl text-sm">
                <Answer message={m} workspaceId={workspace.id} />
              </div>
            ),
          )}
          {pending && (
            <>
              <div className="flex justify-end">
                <p className="max-w-[80%] rounded-2xl rounded-br-sm bg-brand-600 px-4 py-2 text-sm text-on-brand">{pending}</p>
              </div>
              <p className="text-sm text-zinc-500">Reading your pages…</p>
            </>
          )}
          {ask.isError && (
            <p className="text-sm text-rose-600" role="alert">
              {ask.error instanceof ApiError ? ask.error.message : "The question could not be answered."}
            </p>
          )}
          <div ref={bottom} />
        </div>
        <form onSubmit={submit} className="sticky bottom-0 bg-white pt-2 pb-1 dark:bg-zinc-950">
          {!localProvider && ((status.data?.demo && !provider) || (provider === "server" && settings.data?.server_model === "ymer-demo")) && <DemoNote className="mb-1.5" />}
          {!online && <p className="mb-2 text-xs text-zinc-500">Reconnect to ask AI.</p>}
          <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
            <label className="flex items-center gap-1">Model
              <select aria-label="Provider for this question" disabled={ask.isPending} value={localProvider ? "local:" + localProvider : provider} onChange={(e) => { const value = e.target.value; if (value.startsWith("local:")) { setLocalProvider(value.slice(6)); setProvider(""); setModel(""); } else { setLocalProvider(""); const next = value as typeof provider; setProvider(next); setModel(next && next !== "server" ? settings.data?.profiles[next] ?? "" : ""); } }} className="max-w-52 rounded border bg-transparent px-2 py-1">
                <option value="">Account default ({status.data?.model ?? "loading"})</option>
                {settings.data?.server_model && <option value="server">Server: {settings.data.server_model}</option>}
                {Object.entries(settings.data?.profiles ?? {}).map(([key, value]) => <option key={key} value={key}>{key}: {value}</option>)}
                {(settings.data?.local_providers ?? []).map((entry) => <option key={entry.id} value={"local:" + entry.id}>Local: {entry.label}</option>)}
              </select>
            </label>
            {provider && provider !== "server" && <input aria-label="Model ID override" value={model} onChange={(e) => setModel(e.target.value)} maxLength={200} disabled={ask.isPending} className="min-w-0 rounded border bg-transparent px-2 py-1" placeholder="Saved model ID" />}
            <Link to={`/w/${workspace.id}/settings`} className="text-zinc-500 underline">AI settings</Link>
            <button type="button" disabled={ask.isPending} aria-expanded={contextOpen} className="rounded border px-2 py-1" onClick={() => setContextOpen((v) => !v)}>{context.length ? `${context.length} context pages` : "All accessible pages"}</button>
          </div>
          {usedModel && <p className="mb-1 text-xs text-zinc-500">Last answer: {usedModel}</p>}
          {contextOpen && <div className="mb-2 max-h-48 overflow-auto rounded-lg border p-2 text-sm">
            <div className="flex gap-2"><input aria-label="Find context pages" placeholder="Find context pages" value={contextSearch} onChange={(e) => setContextSearch(e.target.value)} className="min-w-0 flex-1 rounded border bg-transparent p-1 text-xs" /><button type="button" disabled={ask.isPending} onClick={() => setContext([])} className="text-xs underline">Use all</button></div>
            <p className="my-1 text-xs text-zinc-500">Select up to 20 pages. Scoped questions search only these indexed pages and omit earlier conversation turns from the model request.</p>
            {(pages.data ?? []).filter((p) => p.title.toLowerCase().includes(contextSearch.toLowerCase()) && p.type !== "folder" && p.type !== "factory").map((p) => <label key={p.id} className="flex items-center gap-2 py-1"><input type="checkbox" checked={context.includes(p.id)} disabled={ask.isPending || (!context.includes(p.id) && context.length >= 20)} onChange={(e) => setContext((old) => e.target.checked ? [...old, p.id] : old.filter((id) => id !== p.id))} /><PageIcon type={p.type} /><span className="truncate">{p.title || "Untitled"}</span></label>)}
          </div>}
          <div className="flex gap-2 rounded-xl border border-zinc-300 bg-white p-1.5 shadow-sm focus-within:border-brand-500 dark:border-zinc-700 dark:bg-zinc-900">
            <textarea
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  send(question);
                }
              }}
              rows={1}
              maxLength={2000}
              placeholder={conversationId ? "Ask a follow-up…" : "Ask anything about your pages…"}
              aria-label="Question"
              className="max-h-40 min-h-9 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm focus:outline-none"
            />
            <button
              type="submit"
              disabled={!question.trim() || ask.isPending || !online || (!!conversationId && (!thread.data || thread.isError))}
              className="self-end rounded-lg bg-brand-600 px-3 py-1.5 text-sm font-medium text-on-brand hover:bg-brand-700 disabled:opacity-50"
            >
              Ask
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
