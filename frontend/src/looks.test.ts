import { describe, expect, it } from "vitest";
import contract from "../../backend/tests/looks_contract.json";
import { compose, EMPTY_LOOK, formOf, lookById, lookProblems, roomFor, sentence, togglePicture, type Look, type LookLimits } from "./looks";

// Looks (DESIGN.md §53, criteria 621 to 629). What these protect, in a person's terms: **what the page shows as "what will be sent" is what the server sends** (the same cases, from the same
// file, that the server's own tests read), and a look is checked at its fields with the server's own limits and words.

const LIMITS: LookLimits = { max: 100, name_chars: 60, text_chars: 600, pictures: 4 };
const ID = (n: number) => String(n).repeat(32).slice(0, 32);

describe("compose", () => {
  it.each(contract.compose)("writes what the contract says: $why", (c) => {
    expect(compose(c.prompt, c.look)).toBe(c.expect);
  });

  it("makes a sentence of one piece: single spaces, a capital, a full stop", () => {
    expect(sentence("  an   old\nkeeper ")).toBe("An old keeper.");
    expect(sentence("already done!")).toBe("Already done!");
    expect(sentence("   ")).toBe("");
  });
});

describe("a look as it is written", () => {
  it("is fine with a name and one of the two texts", () => {
    expect(lookProblems({ ...EMPTY_LOOK, name: "Noir", style: "grainy" }, LIMITS)).toEqual({});
    expect(lookProblems({ ...EMPTY_LOOK, name: "Noir", character: "a keeper" }, LIMITS)).toEqual({});
  });

  it("needs a name, and says which field is wrong", () => {
    expect(lookProblems({ ...EMPTY_LOOK, style: "grainy" }, LIMITS)).toEqual({ name: "Give the look a name." });
    expect(lookProblems({ ...EMPTY_LOOK, name: "x".repeat(61), style: "s" }, LIMITS).name).toBe("The name is 61 characters; the limit is 60.");
  });

  it("needs words for the prompt, and is not told that twice", () => {
    expect(lookProblems({ ...EMPTY_LOOK, name: "Noir" }, LIMITS).style).toMatch(/needs a style or a character/);
    expect(lookProblems(EMPTY_LOOK, LIMITS)).toEqual({ name: "Give the look a name." });
  });

  it("keeps each text to the server's limit", () => {
    const found = lookProblems({ ...EMPTY_LOOK, name: "n", style: "s".repeat(601), character: "c".repeat(601) }, LIMITS);
    expect(found.style).toBe("The style is 601 characters; the limit is 600.");
    expect(found.character).toBe("The character is 601 characters; the limit is 600.");
  });
});

describe("the pictures of a look", () => {
  it("are added while there is room, and taken out again", () => {
    let form = { ...EMPTY_LOOK, name: "n" };
    for (let n = 1; n <= 4; n += 1) form = togglePicture(form, ID(n), LIMITS);
    expect(form.pictures).toHaveLength(4);
    expect(roomFor(form, LIMITS)).toBe(0);
    expect(togglePicture(form, ID(5), LIMITS).pictures).toHaveLength(4); // (no room: nothing changes)
    expect(togglePicture(form, ID(2), LIMITS).pictures).toEqual([ID(1), ID(3), ID(4)]);
  });
});

describe("finding a look", () => {
  const look: Look = { id: ID(1), name: "Noir", style: "grainy", character: "", pictures: [], created_at: "2026-12-07T00:00:00Z", updated_at: "2026-12-07T00:00:00Z" };

  it("is by id, and a look that has gone, or no id, is none", () => {
    expect(lookById([look], ID(1))).toBe(look);
    expect(lookById([look], ID(2))).toBeNull();
    expect(lookById([look], "")).toBeNull();
    expect(lookById([look], undefined)).toBeNull();
  });

  it("makes a form that can be edited without changing the look", () => {
    const form = formOf({ ...look, pictures: [ID(3)] });
    form.pictures.push(ID(4));
    expect(form).toEqual({ name: "Noir", style: "grainy", character: "", pictures: [ID(3), ID(4)] });
  });
});
