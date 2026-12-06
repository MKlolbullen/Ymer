import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import type { Page } from "@/lib/types";
import { useOnline } from "@/offline/connectivity";

export type NavigationEntry = { page: Page; opened_at: string | null };
export type ModifiedEntry = { page: Page; modified_at: string };
export type Dashboard = {
  favourites: NavigationEntry[];
  recents: NavigationEntry[];
  modified: ModifiedEntry[];
  page_count: number;
};

export function dashboardKey(workspaceId: string, userId: string | undefined) {
  return ["dashboard", workspaceId, userId] as const;
}

export function useDashboard(workspaceId: string) {
  const userId = useSession()?.user.id;
  const online = useOnline();
  return useQuery({
    queryKey: dashboardKey(workspaceId, userId),
    queryFn: () => api<Dashboard>(`/workspaces/${workspaceId}/dashboard`),
    enabled: !!userId && online,
    refetchInterval: 30_000,
    staleTime: 5_000,
    // No disk caching for personal navigation history.
    retry: false,
  });
}

export function useDashboardActions(workspaceId: string) {
  const qc = useQueryClient();
  const userId = useSession()?.user.id;
  const key = dashboardKey(workspaceId, userId);
  const base = `/workspaces/${workspaceId}/dashboard`;
  const refresh = () => qc.invalidateQueries({ queryKey: key });
  return {
    favourite: useMutation({
      mutationFn: ({ pageId, favourite }: { pageId: string; favourite: boolean }) =>
        api<void>(`${base}/pages/${pageId}/favourite`, { method: "PUT", json: { favourite } }),
      onSettled: refresh,
    }),
    reorder: useMutation({
      mutationFn: (pageIds: string[]) =>
        api<void>(`${base}/favourites/order`, { method: "PUT", json: { page_ids: pageIds } }),
      onSettled: refresh,
    }),
    opened: useMutation({
      mutationFn: (pageId: string) => api<void>(`${base}/pages/${pageId}/opened`, { method: "POST" }),
      onSuccess: refresh,
    }),
    clearRecents: useMutation({
      mutationFn: () => api<void>(`${base}/recents`, { method: "DELETE" }),
      onSettled: refresh,
    }),
  };
}

export function moveFavourite(ids: string[], id: string, direction: -1 | 1): string[] {
  const index = ids.indexOf(id);
  const next = index + direction;
  if (index < 0 || next < 0 || next >= ids.length) return ids;
  const copy = [...ids];
  [copy[index], copy[next]] = [copy[next]!, copy[index]!];
  return copy;
}
