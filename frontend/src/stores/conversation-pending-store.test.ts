import { beforeEach, describe, expect, it } from "vitest";

import { useConversationPendingStore } from "./conversation-pending-store";

describe("useConversationPendingStore", () => {
  beforeEach(() => {
    useConversationPendingStore.getState().reset();
  });

  it("hides a conversation until it is brought back", () => {
    useConversationPendingStore.getState().hide("c-1");
    expect(useConversationPendingStore.getState().deleting).toEqual({ "c-1": true });

    useConversationPendingStore.getState().unhide("c-1");
    expect(useConversationPendingStore.getState().deleting).toEqual({});
  });

  it("leaves a hide alone when unhiding a conversation that was not pending", () => {
    useConversationPendingStore.getState().hide("c-1");
    useConversationPendingStore.getState().unhide("c-2");
    expect(useConversationPendingStore.getState().deleting).toEqual({ "c-1": true });
  });

  it("reset clears every pending delete", () => {
    useConversationPendingStore.getState().hide("c-1");
    useConversationPendingStore.getState().reset();
    expect(useConversationPendingStore.getState().deleting).toEqual({});
  });
});
