import type { QueryClient } from "@tanstack/react-query";

import { qk } from "@/lib/query-keys";
import type { Conversation, ConversationListResponse } from "@/types";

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

function conversationIn(data: unknown, id: string): Conversation | undefined {
  if (!data || typeof data !== "object") return undefined;
  const cached = data as ConversationListResponse & { pages?: ConversationListResponse[] };
  const pages = Array.isArray(cached.pages) ? cached.pages : [cached];
  for (const page of pages) {
    const found = page.items?.find((item) => item.id === id);
    if (found) return found;
  }
  return undefined;
}

/**
 * The open chat's cached listing row, including one hidden while a delete is
 * waiting. The composer reads ownership from that row; dropping it starts an
 * access check that unmounts unsent text.
 */
export function readCachedConversation(
  queryClient: QueryClient,
  id: string | null,
): Conversation | undefined {
  if (id === null) return undefined;
  for (const queryKey of [qk.conversations.all(), qk.conversationShares.sharedLists()]) {
    for (const [, data] of queryClient.getQueriesData({ queryKey })) {
      const found = conversationIn(data, id);
      if (found) return found;
    }
  }
  return undefined;
}
