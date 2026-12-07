import { useEffect, useState, type ReactNode } from "react";
import { House, Import, Inbox, LayoutTemplate, Menu, Search, Server, Settings, ShieldCheck, Sparkles, Star, Users } from "lucide-react";
import { NavLink, useNavigate } from "react-router";

import { useAiStatus } from "@/ai/api";
import { useWorkspaceDatabaseEvents } from "@/database/live";
import { useDashboard } from "@/dashboard/api";
import { CHANGE_SERVER_URL, IN_APP } from "@/lib/app";
import { logout, useSession } from "@/lib/auth";
import { usePages } from "@/lib/queries";
import { WorkspacePresence } from "./WorkspacePresence";
import { useOnline } from "@/offline/connectivity";
import { usePendingPages } from "@/offline/store";
import { useBackgroundSync } from "@/offline/sync";
import { atLeast, type Workspace } from "@/lib/types";
import { TemplatesDialog, type TemplatesTab } from "@/templates/TemplatesDialog";

import { AppearancePicker } from "./AppearancePicker";
import { ApiStatus } from "./ApiStatus";
import { Icon, PageIcon } from "./icons";
import { NewPageButton, PageTree } from "./PageTree";
import { SearchDialog } from "./SearchDialog";

type Props = {
  workspace: Workspace;
  workspaces: Workspace[];
  header?: ReactNode;
  searchOpen: boolean;
  setSearchOpen: (open: boolean) => void;
  children: ReactNode;
};

/** Layout: sidebar (workspace switcher, page tree, account) plus header and content. */
export function AppShell({ workspace, workspaces, header, searchOpen, setSearchOpen, children }: Props) {
  const navigate = useNavigate();
  const session = useSession();
  const pages = usePages(workspace.id);
  const [menuOpen, setMenuOpen] = useState(false);
  const dashboard = useDashboard(workspace.id);
  const [library, setLibrary] = useState<TemplatesTab | null>(null);
  const ai = useAiStatus();
  const online = useOnline();
  const databaseLive = useWorkspaceDatabaseEvents(workspace.id, session?.user.id, workspace.role !== null, online);
  const pending = usePendingPages(session?.user.id);
  useBackgroundSync(session?.user.id);

  const signOut = () => {
    if (
      pending.length &&
      !window.confirm(
        `${pending.length === 1 ? "1 page has" : `${pending.length} pages have`} offline edits that have not synced yet. Signing out deletes them. Sign out anyway?`,
      )
    )
      return;
    void logout();
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setSearchOpen]);

  const navClass = ({ isActive }: { isActive: boolean }) =>
    `flex w-full items-center gap-2 rounded-md px-2 py-1 text-sm hover:bg-zinc-200/60 dark:hover:bg-zinc-800 ${
      isActive ? "bg-brand-50 font-semibold text-brand-700 dark:bg-zinc-800 dark:text-brand-500" : "text-zinc-600 dark:text-zinc-400"
    }`;

  const sidebar = (
    <>
      <div className="flex h-14 items-center gap-2 px-3">
        <img src="/favicon.svg" alt="" className="size-6" />
        <select
          aria-label="Workspace"
          value={workspace.id}
          onChange={(e) => {
            if (e.target.value === "__new") navigate("/new-workspace");
            else navigate(`/w/${e.target.value}`);
          }}
          className="min-w-0 flex-1 truncate rounded-md bg-transparent py-1 text-sm font-semibold hover:bg-zinc-200/60 focus:outline-none dark:hover:bg-zinc-800"
        >
          {workspaces.map((w) => (
            <option key={w.id} value={w.id}>
              {w.name}
            </option>
          ))}
          <option value="__new">+ New workspace…</option>
        </select>
      </div>
      <div className="space-y-0.5 px-1">
        <NavLink end to={`/w/${workspace.id}`} className={navClass} onClick={() => setMenuOpen(false)}>
          <Icon icon={House} /> Home
        </NavLink>
        <NavLink to={`/w/${workspace.id}/proposals`} className={navClass} onClick={() => setMenuOpen(false)}>
          <Icon icon={Inbox} /> Proposals
        </NavLink>
        <button
          onClick={() => {
            setMenuOpen(false);
            setSearchOpen(true);
          }}
          className={navClass({ isActive: false })}
        >
          <Icon icon={Search} /> Search
          <kbd className="ml-auto text-xs text-zinc-400 pointer-coarse:hidden">Ctrl K</kbd>
        </button>
        {ai.data?.enabled && (
          <NavLink to={`/w/${workspace.id}/ask`} className={navClass} onClick={() => setMenuOpen(false)}>
            <Icon icon={Sparkles} /> Ask AI
          </NavLink>
        )}
        {atLeast(workspace.role, "editor") && (
          <>
            <button
              onClick={() => {
                setMenuOpen(false);
                setLibrary("templates");
              }}
              className={navClass({ isActive: false })}
            >
              <Icon icon={LayoutTemplate} /> Templates
            </button>
            <button
              onClick={() => {
                setMenuOpen(false);
                setLibrary("import");
              }}
              className={navClass({ isActive: false })}
            >
              <Icon icon={Import} /> Import
            </button>
          </>
        )}
        {workspace.role !== null && (
          <NavLink to={`/w/${workspace.id}/members`} className={navClass} onClick={() => setMenuOpen(false)}>
            <Icon icon={Users} /> Members
          </NavLink>
        )}
        {workspace.role !== null && (
          <NavLink to={`/w/${workspace.id}/portal`} className={navClass} onClick={() => setMenuOpen(false)}>
            <Icon icon={Inbox} /> Customer portal
          </NavLink>
        )}
        {workspace.role === "owner" && (
          <NavLink to={`/w/${workspace.id}/activity`} className={navClass} onClick={() => setMenuOpen(false)}>
            <Icon icon={ShieldCheck} /> Activity log
          </NavLink>
        )}
      </div>
      {!dashboard.isError && !!dashboard.data?.favourites.length && (
        <nav aria-label="Favourites" className="max-h-40 shrink-0 overflow-y-auto px-1 pt-3">
          <div className="flex items-center gap-1 px-2 pb-1 text-xs font-medium uppercase text-zinc-500"><Icon icon={Star} size={12} /> Favourites</div>
          {dashboard.data.favourites.map(({ page }) => (
            <NavLink key={page.id} to={`/w/${workspace.id}/p/${page.id}`} className={navClass} onClick={() => setMenuOpen(false)}>
              <PageIcon type={page.type} /><span className="truncate">{page.title || "Untitled"}</span>
            </NavLink>
          ))}
        </nav>
      )}
      <div className="flex items-center justify-between px-3 pt-3 pb-1">
        <span className="text-xs font-medium tracking-wide text-zinc-500 uppercase">Pages</span>
        {atLeast(workspace.role, "editor") && (
          <NewPageButton
            workspaceId={workspace.id}
            parentId={null}
            label="New page"
            onCreated={() => setMenuOpen(false)}
            className="rounded px-1.5 text-sm text-zinc-500 hover:bg-zinc-200/60 hover:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-white"
          />
        )}
      </div>
      <nav aria-label="Pages" className="flex-1 overflow-y-auto px-1 pb-2" onClick={() => setMenuOpen(false)}>
        {pages.data ? <PageTree pages={pages.data} workspaceId={workspace.id} /> : <p className="px-3 text-xs text-zinc-500">Loading…</p>}
      </nav>
      <div className="space-y-2 border-t border-zinc-200 px-3 py-3 dark:border-zinc-800">
        <div className="flex items-center justify-between gap-2">
          <span className="truncate text-sm" title={session?.user.email}>
            {session?.user.display_name}
          </span>
          <button
            onClick={signOut}
            disabled={!online}
            title={online ? undefined : "Reconnect to sign out"}
            className="text-xs text-zinc-500 hover:text-zinc-900 disabled:opacity-50 dark:hover:text-white"
          >
            Sign out
          </button>
        </div>
        <NavLink to={`/w/${workspace.id}/settings`} className={navClass} onClick={() => setMenuOpen(false)}>
          <Icon icon={Settings} /> AI settings
        </NavLink>
        {IN_APP && (
          <a href={CHANGE_SERVER_URL} className={navClass({ isActive: false })}>
            <Icon icon={Server} /> Change server
          </a>
        )}
        <AppearancePicker />
        {pending.length > 0 && (
          <p className="text-xs text-amber-700 dark:text-amber-300" role="status">
            {pending.length === 1 ? "1 page" : `${pending.length} pages`} with offline edits, waiting to sync
          </p>
        )}
        <ApiStatus />
      </div>
    </>
  );

  return (
    <div className="flex h-full">
      <aside className="workspace-sidebar hidden w-64 shrink-0 flex-col border-r border-zinc-200 bg-zinc-50 md:flex dark:border-zinc-800 dark:bg-zinc-900">
        {sidebar}
      </aside>
      {menuOpen && (
        <div className="fixed inset-0 z-40 md:hidden" onClick={() => setMenuOpen(false)}>
          <div className="absolute inset-0 bg-black/30" />
          <aside
            className="workspace-sidebar absolute inset-y-0 left-0 flex w-72 max-w-[85%] flex-col bg-zinc-50 dark:bg-zinc-900"
            onClick={(e) => e.stopPropagation()}
          >
            {sidebar}
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-3 border-b border-zinc-200 px-4 sm:px-6 dark:border-zinc-800">
          <button
            className="-ml-1 rounded p-1 text-zinc-600 md:hidden"
            aria-label="Open menu"
            onClick={() => setMenuOpen(true)}
          >
            <Icon icon={Menu} size={20} />
          </button>
          <div className="flex min-w-0 flex-1 items-center gap-3">{header}</div>
          {workspace.role !== null && <WorkspacePresence workspaceId={workspace.id} online={online} />}
          {online && workspace.role !== null && <span className="hidden shrink-0 text-xs text-zinc-500 sm:inline" title={databaseLive ? "Receiving live database updates" : "Database updates use periodic refresh"}>{databaseLive ? "Live databases" : "Database sync: polling"}</span>}
          {!online && (
            <span
              role="status"
              title="Pages you have opened before still work. Edits sync when you reconnect."
              className="shrink-0 rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-950 dark:text-amber-200"
            >
              Offline
            </span>
          )}
        </header>
        <main className="flex-1 overflow-y-auto px-4 py-6 sm:px-6">{children}</main>
      </div>
      {searchOpen && <SearchDialog workspaceId={workspace.id} onClose={() => setSearchOpen(false)} />}
      {library && (
        <TemplatesDialog workspaceId={workspace.id} parentId={null} initialTab={library} onClose={() => setLibrary(null)} />
      )}
    </div>
  );
}
