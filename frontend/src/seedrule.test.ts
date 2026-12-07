// The words the page says about the seeds of a run, and when a repeat must ask for the older rule (DESIGN.md §57, criteria 656 and 657). One module for the Images, Music and Vector tabs, so these
// tests are the one place that says what all three do. They protect two things: a run made since 1.32 is never said to have seeds "from 10 to 12" (they are not), and a run made before is never
// said to have anything else (they are), and a repeat of an older run always asks for the rule it was made with, or it would make different pictures, tracks and drawings.
import { describe, expect, it } from "vitest";
import { olderSeedRule, seedsText } from "./seedrule";

describe("seedsText", () => {
  it("one picture, track or drawing is its seed, under either rule", () => {
    expect(seedsText(123, 1, true)).toBe("seed 123");
    expect(seedsText(123, 1, undefined)).toBe("seed 123");
    expect(seedsText(123, 1, false)).toBe("seed 123");
  });

  it("several made since 1.32 are the seed and how many others, not a range", () => {
    expect(seedsText(123, 4, true)).toBe("seed 123 and 3 others");
    expect(seedsText(123, 2, true)).toBe("seed 123 and 1 other");
    expect(seedsText(123, 8, true)).not.toContain("–");
  });

  it("several made before are a range, as they always were", () => {
    expect(seedsText(10, 3, undefined)).toBe("seeds 10–12"); // no record of the rule: the older one
    expect(seedsText(10, 3, false)).toBe("seeds 10–12"); // a repeat of such a run, which asked for the older rule
    expect(seedsText(7, 2, undefined)).toBe("seeds 7–8");
  });
});

describe("olderSeedRule: whether a repeat must ask for the older rule", () => {
  it("is so for several made before 1.32, with no record or a record of the older rule", () => {
    expect(olderSeedRule(4, undefined)).toBe(true);
    expect(olderSeedRule(2, false)).toBe(true);
  });

  it("is not so for several made since, nor for one, whatever the record says", () => {
    expect(olderSeedRule(4, true)).toBe(false);
    for (const spread of [undefined, true, false]) expect(olderSeedRule(1, spread)).toBe(false); // one is the same under both rules: the request stays what it always was
  });
});
