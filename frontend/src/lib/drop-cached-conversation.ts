import type { QueryClient } from "@tanstack/react-query";

import { qk } from "@/lib/query-keys";

interface CachedList {
  items?: { id: string }[];
  total?: number;
  pages?: CachedList[];
}

function stripList(data: CachedList, id: string): CachedList {
  if (!data.items) return data;
  const items = data.items.filter((item) => item.id !== id);
  const removed = data.items.length - items.length;
  if (!removed) return data;
  return data.total === undefined
    ? { ...data, items }
    : { ...data, items, total: Math.max(0, data.total - removed) };
}

function stripCached(data: unknown, id: string): unknown {
  if (!data || typeof data !== "object") return data;
  const cached = data as CachedList;
  if (Array.isArray(cached.pages)) {
    let changed = false;
    const pages = cached.pages.map((page) => {
      const next = stripList(page, id);
      if (next !== page) changed = true;
      return next;
    });
    return changed ? { ...cached, pages } : data;
  }
  return stripList(cached, id);
}

/**
 * Remove a deleted chat from every cached conversation listing, including
 * inactive board, search, widget, project and shared lists. A refetch that
 * fails must not put the row back from a stale cache.
 */
export function dropCachedConversation(queryClient: QueryClient, id: string): void {
  for (const queryKey of [qk.conversations.all(), qk.conversationShares.sharedLists()]) {
    queryClient.setQueriesData({ queryKey }, (data) => stripCached(data, id));
  }
}
