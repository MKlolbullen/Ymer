import { QueryClient } from "@tanstack/react-query";

import { ApiError } from "./api";
import { beforeSessionChange } from "./session";

const createQueryClient = () => new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      // Always try the request: offline, the service worker answers from its cache.
      networkMode: "offlineFirst",
      retry: (count, error) => navigator.onLine && !(error instanceof ApiError && error.status < 500) && count < 2,
    },
  },
});

export let queryClient = createQueryClient();

beforeSessionChange(() => {
  // Cancellation takes effect synchronously, even when a query ignores its AbortSignal.
  // Clear only after cancelling so a late response cannot restore the previous user.
  void queryClient.cancelQueries();
  queryClient.clear();
  // Mutations cannot be cancelled. Their callbacks retain the retired client, never
  // the next account's cache. App subscribes to session changes to replace its provider.
  queryClient = createQueryClient();
});
