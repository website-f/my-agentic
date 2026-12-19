import { describe, expect, it } from "vitest";

import type { WaMessage } from "./wa";
import { ackLevel, dayKind, foldText, formatBytes, formatDuration, isLong, layout, linkify, mergeMessages, nameColor, sendKind } from "./wa-ui";

const msg = (id: string, at: string, from_me = false, sender = "60100000009@c.us"): WaMessage => ({
  id, at, from_me, sender, sender_name: null, text: id, ack: null, media: null, reply_to: null, ai: false,
});

describe("day chips", () => {
  const now = new Date(2026, 11, 19, 15, 0);
  it("says today, yesterday, a weekday this week, then a date", () => {
    expect(dayKind(new Date(2026, 11, 19, 1, 0).toISOString(), now).kind).toBe("today");
    expect(dayKind(new Date(2026, 11, 18, 23, 59).toISOString(), now).kind).toBe("yesterday");
    expect(dayKind(new Date(2026, 11, 15, 9, 0).toISOString(), now).kind).toBe("weekday");
    const old = dayKind(new Date(2026, 10, 2).toISOString(), now);
    expect(old).toMatchObject({ kind: "date", withYear: false });
    expect(dayKind(new Date(2025, 10, 2).toISOString(), now)).toMatchObject({ kind: "date", withYear: true });
  });
});

describe("message runs", () => {
  it("starts a new run on a new day, a new sender or a long pause", () => {
    const rows = layout([
      msg("a", new Date(2026, 11, 18, 10, 0).toISOString()),
      msg("b", new Date(2026, 11, 19, 10, 0).toISOString()),
      msg("c", new Date(2026, 11, 19, 10, 1).toISOString()),
      msg("d", new Date(2026, 11, 19, 10, 2).toISOString(), true),
      msg("e", new Date(2026, 11, 19, 10, 30).toISOString(), true),
    ]);
    expect(rows.map((r) => r.newDay)).toEqual([true, true, false, false, false]);
    expect(rows.map((r) => r.first)).toEqual([true, true, false, true, true]);
    expect(rows.map((r) => r.last)).toEqual([true, false, true, true, true]);
  });

  it("merges pages by id, oldest first, the newest copy winning", () => {
    const a = msg("a", "2026-12-19T01:00:00Z");
    const b = msg("b", "2026-12-19T02:00:00Z");
    const b2 = { ...b, ack: 3 };
    const merged = mergeMessages([b, a], [b2]);
    expect(merged.map((m) => m.id)).toEqual(["a", "b"]);
    expect(merged[1]!.ack).toBe(3);
  });
});

describe("text and media helpers", () => {
  it("finds links", () => {
    expect(linkify("see https://example.com/a?b=1. and www.test.my!")).toEqual([
      { text: "see " },
      { text: "https://example.com/a?b=1", href: "https://example.com/a?b=1" },
      { text: ". and " },
      { text: "www.test.my", href: "https://www.test.my" },
      { text: "!" },
    ]);
    expect(linkify("no links")).toEqual([{ text: "no links" }]);
  });

  it("folds long messages", () => {
    expect(isLong("short")).toBe(false);
    const long = "x".repeat(2000);
    expect(isLong(long)).toBe(true);
    expect(foldText(long).length).toBeLessThan(800);
  });

  it("formats sizes, lengths, ticks and kinds", () => {
    expect(formatBytes(2048)).toBe("2 KB");
    expect(formatBytes(3.4 * 1024 * 1024)).toBe("3.4 MB");
    expect(formatDuration(7)).toBe("0:07");
    expect(formatDuration(3723)).toBe("1:02:03");
    expect(ackLevel("READ")).toBe(3);
    expect(ackLevel(2)).toBe(2);
    expect(ackLevel(-1)).toBe(-1);
    expect(sendKind("image/png")).toBe("image");
    expect(sendKind("image/gif")).toBe("document");
    expect(sendKind("video/quicktime")).toBe("video");
    expect(nameColor("a")).toBe(nameColor("a"));
  });
});
