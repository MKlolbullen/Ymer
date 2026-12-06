import { ArrowDown, ArrowUp, Clock, History, Import, LayoutTemplate, Search, Star } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { Icon, PageIcon } from "@/components/icons";
import { NEW_PAGE_TYPES } from "@/components/PageTree";
import { timeAgo } from "@/lib/format";
import { useCreatePage } from "@/lib/queries";
import { atLeast, type Page, type Workspace } from "@/lib/types";
import { useOnline } from "@/offline/connectivity";
import { TemplatesDialog, type TemplatesTab } from "@/templates/TemplatesDialog";

import { moveFavourite, useDashboard, useDashboardActions } from "./api";

const buttonClass = "inline-flex items-center gap-2 rounded-md border border-zinc-200 px-3 py-2 text-sm hover:bg-zinc-100 disabled:opacity-40 dark:border-zinc-800 dark:hover:bg-zinc-800";

function PageLink({ page, subtitle }: { page: Page; subtitle?: string }) {
  return (
    <Link to={`/w/${page.workspace_id}/p/${page.id}`} className="flex min-w-0 flex-1 items-center gap-3 rounded-md px-2 py-2 hover:bg-zinc-100 dark:hover:bg-zinc-800">
      <PageIcon type={page.type} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium">{page.title || "Untitled"}</span>
        {subtitle && <span className="block text-xs text-zinc-500">{subtitle}</span>}
      </span>
    </Link>
  );
}

export function WorkspaceDashboard({ workspace, openSearch }: { workspace: Workspace; openSearch: () => void }) {
  const navigate = useNavigate();
  const dashboard = useDashboard(workspace.id);
  const actions = useDashboardActions(workspace.id);
  const create = useCreatePage(workspace.id);
  const online = useOnline();
  const [library, setLibrary] = useState<TemplatesTab | null>(null);
  const canCreate = atLeast(workspace.role, "editor");
  const favourites = dashboard.data?.favourites ?? [];
  const recents = dashboard.data?.recents ?? [];
  const modified = dashboard.data?.modified ?? [];
  const ids = favourites.map(({ page }) => page.id);
  const busy = actions.favourite.isPending || actions.reorder.isPending || !online;

  return (
    <div className="mx-auto max-w-5xl space-y-8">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-zinc-500">Workspace home</p>
          <h1 className="mt-1 text-3xl font-semibold tracking-tight">{workspace.name}</h1>
          <p className="mt-2 text-sm text-zinc-500">{dashboard.data ? dashboard.data.page_count + " accessible pages · " : ""}Pick up where you left off.</p>
        </div>
        <button type="button" className={buttonClass} onClick={openSearch}><Icon icon={Search} /> Search workspace</button>
      </div>
      {canCreate && <section aria-label="Quick create">
        <h2 className="mb-3 text-sm font-semibold">Quick create</h2>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
          {NEW_PAGE_TYPES.map(({ type, label }) => (
            <button type="button" key={type} disabled={!online || create.isPending}
              className={buttonClass}
              onClick={() => create.mutate({ type }, { onSuccess: (page) => navigate(`/w/${workspace.id}/p/${page.id}`) })}>
              <PageIcon type={type} /> {label}
            </button>
          ))}
          <button type="button" disabled={!online} className={buttonClass} onClick={() => setLibrary("templates")}><Icon icon={LayoutTemplate} /> Templates</button>
          <button type="button" disabled={!online} className={buttonClass} onClick={() => setLibrary("import")}><Icon icon={Import} /> Import</button>
        </div>
        {create.isError && <p role="alert" className="mt-2 text-sm text-rose-600">Could not create the page. Try again.</p>}
      </section>}
      {!online && <p role="status" className="text-sm text-zinc-500">Offline. Reconnect to load or change personal navigation history.</p>}
      {online && dashboard.isPending && <p role="status" className="text-sm text-zinc-500">Loading dashboard…</p>}
      {dashboard.isError && <p role="alert" className="text-sm text-rose-600">Could not load the dashboard. <button className="underline" onClick={() => void dashboard.refetch()}>Retry</button></p>}
      {dashboard.data && !dashboard.isError && <>
        <section>
          <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold"><Icon icon={Star} /> Favourites</h2>
          <div className="rounded-xl border border-zinc-200 p-2 dark:border-zinc-800">
            {favourites.length === 0 && <p className="p-3 text-sm text-zinc-500">Star any page using its toolbar to add it here.</p>}
            {favourites.map(({ page }, i) => <div key={page.id} className="flex items-center gap-1">
              <PageLink page={page} />
              <button type="button" aria-label={"Move " + (page.title || "Untitled") + " up"} disabled={busy || i === 0} onClick={() => actions.reorder.mutate(moveFavourite(ids, page.id, -1))} className="rounded p-1.5 text-zinc-500 disabled:opacity-30"><Icon icon={ArrowUp} /></button>
              <button type="button" aria-label={"Move " + (page.title || "Untitled") + " down"} disabled={busy || i === favourites.length - 1} onClick={() => actions.reorder.mutate(moveFavourite(ids, page.id, 1))} className="rounded p-1.5 text-zinc-500 disabled:opacity-30"><Icon icon={ArrowDown} /></button>
              <button type="button" aria-label={"Remove " + (page.title || "Untitled") + " from favourites"} disabled={busy} onClick={() => actions.favourite.mutate({ pageId: page.id, favourite: false })} className="rounded p-1.5 text-amber-500 disabled:opacity-30"><Icon icon={Star} className="fill-amber-400" /></button>
            </div>)}
          </div>
          {(actions.reorder.isError || actions.favourite.isError) && <p role="alert" className="mt-2 text-sm text-rose-600">Could not save favourites. Refresh and retry.</p>}
        </section>
        <div className="grid gap-6 md:grid-cols-2">
          <section>
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 text-sm font-semibold"><Icon icon={Clock} /> Recently opened</h2>
              {recents.length > 0 && <button type="button" disabled={!online || actions.clearRecents.isPending} className="text-xs text-zinc-500 underline disabled:opacity-40" onClick={() => { if (window.confirm("Clear your recent page history in this workspace?")) actions.clearRecents.mutate(); }}>Clear history</button>}
            </div>
            <div className="rounded-xl border border-zinc-200 p-2 dark:border-zinc-800">
              {recents.length === 0 && <p className="p-3 text-sm text-zinc-500">Pages you open will appear here.</p>}
              {recents.map(({ page, opened_at }) => <PageLink key={page.id} page={page} subtitle={opened_at ? timeAgo(opened_at) : undefined} />)}
            </div>
            {actions.clearRecents.isError && <p role="alert" className="mt-2 text-sm text-rose-600">Could not clear history.</p>}
          </section>
          <section>
            <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold"><Icon icon={History} /> Recently modified</h2>
            <div className="rounded-xl border border-zinc-200 p-2 dark:border-zinc-800">
              {modified.length === 0 && <p className="p-3 text-sm text-zinc-500">No accessible pages yet.</p>}
              {modified.map(({ page, modified_at }) => <PageLink key={page.id} page={page} subtitle={timeAgo(modified_at)} />)}
            </div>
          </section>
        </div>
      </>}
      {library && <TemplatesDialog workspaceId={workspace.id} parentId={null} initialTab={library} onClose={() => setLibrary(null)} />}
    </div>
  );
}
