import { describe, expect, it } from "vitest";
import VECTORS from "../../backend/tests/video_estimate_vectors.json";
import type { VideoEstimateTable } from "./types";
import { estimateClip, estimateFromHistory, estimateSeconds, workSeconds } from "./video";

// The page's video time estimate against the answers the SERVER's port must give (DESIGN.md §46.8 and §47.4). The Queue panel is told a time for every job by the server, and a clip's
// card works it out here: they must say the same thing. `backend/tests/video_estimate_vectors.json` was made by running this very code; `backend/tests/test_video_estimate.py` holds the
// server's port to the same answers. If this test fails, the page's rule changed: the port in `backend/studio/video/estimate.py` has to change with it, and the file be made again.

type Query = { seconds: number; width: number; height: number; fps: number; estimate_seconds: number; work_seconds: number; from_history: { seconds: number; samples: number } | null; clip: { seconds: number; from: string } | null };

describe("the page's video estimate is what the vectors say, which the server's port is held to as well", () => {
  for (const testCase of VECTORS.cases as unknown as { name: string; table: VideoEstimateTable; queries: Query[] }[]) {
    it(testCase.name, () => {
      expect(testCase.queries).toHaveLength(13);
      for (const q of testCase.queries) {
        const where = `${q.seconds} s ${q.width}x${q.height} ${q.fps} fps`;
        if (testCase.table.points.length) expect(estimateSeconds(testCase.table, q.seconds, q.width, q.height, q.fps), where).toBeCloseTo(q.estimate_seconds, 9);
        expect(workSeconds(testCase.table, q.seconds, q.width, q.height, q.fps), where).toBeCloseTo(q.work_seconds, 9);
        const history = estimateFromHistory(testCase.table, q.seconds, q.width, q.height, q.fps);
        if (q.from_history === null) expect(history, where).toBeNull();
        else {
          expect(history?.seconds, where).toBeCloseTo(q.from_history.seconds, 9);
          expect(history?.samples, where).toBe(q.from_history.samples);
        }
        const clip = estimateClip(testCase.table, q.seconds, q.width, q.height, q.fps);
        if (q.clip === null) expect(clip, where).toBeNull();
        else {
          expect(clip?.seconds, where).toBeCloseTo(q.clip.seconds, 9);
          expect(clip?.from, where).toBe(q.clip.from);
        }
      }
    });
  }
});
