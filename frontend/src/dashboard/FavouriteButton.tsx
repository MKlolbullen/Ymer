import { Star } from "lucide-react";

import { Icon } from "@/components/icons";
import type { Page } from "@/lib/types";
import { useOnline } from "@/offline/connectivity";

import { useDashboard, useDashboardActions } from "./api";

export function FavouriteButton({ page }: { page: Page }) {
  const dashboard = useDashboard(page.workspace_id);
  const { favourite } = useDashboardActions(page.workspace_id);
  const online = useOnline();
  const selected = !!dashboard.data?.favourites.some((entry) => entry.page.id === page.id);
  const label = selected ? "Remove from favourites" : "Add to favourites";
  return (
    <span className="inline-flex items-center gap-1">
      <button type="button" aria-label={label} aria-pressed={selected} title={label}
        disabled={!online || !dashboard.data || dashboard.isError || favourite.isPending}
        onClick={() => favourite.mutate({ pageId: page.id, favourite: !selected })}
        className="rounded-md p-1.5 text-zinc-500 hover:bg-zinc-100 disabled:opacity-40 dark:hover:bg-zinc-800">
        <Icon icon={Star} className={selected ? "fill-amber-400 text-amber-500" : ""} />
      </button>
      {favourite.isError && <span role="alert" className="text-xs text-rose-600">Could not save favourite.</span>}
    </span>
  );
}
