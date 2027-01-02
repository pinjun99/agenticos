import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { qk } from "@/lib/query-keys";

import { dropCachedConversation, readCachedConversation } from "./drop-cached-conversation";

describe("dropCachedConversation", () => {
  it("removes the chat from lists, boards, searches, project pages and shares", () => {
    const client = new QueryClient();
    client.setQueryData(qk.conversations.list("all"), {
      items: [{ id: "gone" }, { id: "kept" }],
      total: 2,
    });
    client.setQueryData(qk.conversations.boardColumn("todo", "org"), {
      items: [{ id: "gone" }],
      total: 1,
    });
    client.setQueryData(qk.conversations.search("notes"), {
      items: [{ id: "gone" }, { id: "kept" }],
    });
    client.setQueryData(qk.conversations.inProject("p-1"), {
      pages: [{ items: [{ id: "gone" }, { id: "kept" }], total: 2 }],
      pageParams: [0],
    });
    client.setQueryData(qk.conversationShares.sharedWithMe(0, 50), {
      items: [{ id: "gone" }, { id: "kept" }],
      total: 2,
    });
    client.setQueryData(qk.conversations.messages("gone"), {
      items: [{ id: "m-1" }],
    });

    dropCachedConversation(client, "gone");

    expect(client.getQueryData(qk.conversations.list("all"))).toEqual({
      items: [{ id: "kept" }],
      total: 1,
    });
    expect(client.getQueryData(qk.conversations.boardColumn("todo", "org"))).toEqual({
      items: [],
      total: 0,
    });
    expect(client.getQueryData(qk.conversations.search("notes"))).toEqual({
      items: [{ id: "kept" }],
    });
    expect(client.getQueryData(qk.conversations.inProject("p-1"))).toEqual({
      pages: [{ items: [{ id: "kept" }], total: 1 }],
      pageParams: [0],
    });
    expect(client.getQueryData(qk.conversationShares.sharedWithMe(0, 50))).toEqual({
      items: [{ id: "kept" }],
      total: 1,
    });
    expect(client.getQueryData(qk.conversations.messages("gone"))).toEqual({
      items: [{ id: "m-1" }],
    });
  });

  it("leaves unrelated cache entries alone", () => {
    const client = new QueryClient();
    client.setQueryData(qk.conversations.projectOf("c-1"), { project_id: "p-1" });
    dropCachedConversation(client, "c-1");
    expect(client.getQueryData(qk.conversations.projectOf("c-1"))).toEqual({ project_id: "p-1" });
    dropCachedConversation(client, "missing");
    client.setQueryData(qk.conversations.inProject("p-1"), {
      pages: [{ items: [{ id: "kept" }], total: 1 }],
      pageParams: [0],
    });
    dropCachedConversation(client, "gone");
    expect(client.getQueryData(qk.conversations.inProject("p-1"))).toEqual({
      pages: [{ items: [{ id: "kept" }], total: 1 }],
      pageParams: [0],
    });
    client.setQueryData(["conversations", "flag"], true);
    dropCachedConversation(client, "gone");
    expect(client.getQueryData(["conversations", "flag"])).toBe(true);
  });

  it("reads a hidden chat from the cached listing", () => {
    const client = new QueryClient();
    client.setQueryData(qk.conversations.list("all"), {
      items: [{ id: "open", user_id: "reader" }],
      total: 1,
    });
    expect(readCachedConversation(client, "open")).toEqual({ id: "open", user_id: "reader" });
    expect(readCachedConversation(client, "missing")).toBeUndefined();
    expect(readCachedConversation(client, null)).toBeUndefined();
  });
});
