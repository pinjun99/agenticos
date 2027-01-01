"use client";

import { create } from "zustand";

interface ConversationPendingStoreState {
  /**
   * Conversations hidden while a delete waits out its undo window: every list
   * leaves them out until the delete is sent, or brings them back.
   */
  deleting: Record<string, true>;
  hide: (id: string) => void;
  unhide: (id: string) => void;
  reset: () => void;
}

/**
 * Ephemeral chat-list state: nothing here is server data.
 *
 * A delete the reader can still take back has not reached the server, so the
 * lists cannot learn it from a refetch. The hide lives here so the sidebar,
 * search, widgets and the board all leave the same row out.
 */
export const useConversationPendingStore = create<ConversationPendingStoreState>((set) => ({
  deleting: {},
  hide: (id) =>
    set((state) => ({
      deleting: { ...state.deleting, [id]: true },
    })),
  unhide: (id) =>
    set((state) => {
      if (!(id in state.deleting)) return state;
      const deleting = { ...state.deleting };
      delete deleting[id];
      return { deleting };
    }),
  reset: () => set({ deleting: {} }),
}));
