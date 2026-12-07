// The seeds of a run's pictures, tracks and drawings, as the page says them and as it repeats a run (DESIGN.md §57). One place for the Images, Music and Vector tabs, because they follow one rule.
//
// Until 1.32 the pictures of a run were `seed`, `seed + 1`, ... Since then the first has the seed asked for and the others have seeds far from it and from each other (backend/studio/seeds.py).
// A run says which rule it used in its options (`seed_spread: true`); a run made before has no such record and is read as the older rule. The page does not work the seeds out: each picture, track
// and drawing carries the seed it was made with, and these two functions only say the run's seeds in words and know when a repeat must ask for the older rule.

/** Whether a repeat of this run (Retry, Regenerate larger) has to ask the server for the OLDER rule, so that it makes the same pictures the run did: it has several, and it does not say it used the
 *  new rule. One picture (or track, or drawing) is the same under both rules, so nothing is asked for it and the request stays what it always was. */
export function olderSeedRule(count: number, spread: boolean | undefined): boolean {
  return count > 1 && spread !== true;
}

/** A run's seeds as a card says them. Several made since 1.32 are the seed and others that are not in a range ("seed 123 and 3 others"; each one's own seed is on its label and in the viewer);
 *  several made before are `seed`, `seed + 1`, ... and are a range, as they always were ("seeds 10–12"). */
export function seedsText(seed: number, count: number, spread: boolean | undefined): string {
  if (count <= 1) return `seed ${seed}`;
  if (spread === true) return `seed ${seed} and ${count - 1} ${count - 1 === 1 ? "other" : "others"}`;
  return `seeds ${seed}–${seed + count - 1}`;
}
