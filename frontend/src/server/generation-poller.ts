/**
 * Step Functions poller
 * =====================
 * Checks the Step Functions execution for a song and moves the song to its
 * final state. Called by GET /api/generation/status/[songId], which the
 * track list polls every few seconds while songs are pending.
 *
 * This is a plain server module, NOT a "use server" file, so it cannot be
 * called directly from the browser. Callers must check ownership first.
 *
 * Credits: one credit is reserved when the song is queued
 * (actions/generation.ts). On success nothing changes; on failure the credit
 * is refunded. Every status transition is a conditional update on
 * status = "processing", so concurrent polls can never apply it twice.
 */

import { SFNClient, DescribeExecutionCommand } from "@aws-sdk/client-sfn";
import { db } from "~/server/db";
import { env } from "~/env";

const sfnClient = new SFNClient({
  region: env.AWS_REGION,
  credentials: {
    accessKeyId: env.AWS_ACCESS_KEY_ID,
    secretAccessKey: env.AWS_SECRET_ACCESS_KEY_ID,
  },
});

// Execution output = return value of the last state (lambda_finalize.py).
interface StepFunctionsOutput {
  song_id?: string;
  s3_key?: string;
  cover_image_s3_key?: string;
  categories?: string[];
}

export type PollResult =
  | { status: "processing" }
  | { status: "succeeded" }
  | { status: "failed"; reason: string };

/** Mark a processing song failed and refund its credit, exactly once. */
async function failSong(songId: string, userId: string) {
  await db.$transaction(async (tx) => {
    const moved = await tx.song.updateMany({
      where: { id: songId, status: "processing" },
      data: { status: "failed" },
    });
    if (moved.count === 1) {
      await tx.user.update({
        where: { id: userId },
        data: { credits: { increment: 1 } },
      });
    }
  });
}

export async function pollSongStatus(songId: string): Promise<PollResult> {
  const song = await db.song.findUniqueOrThrow({
    where: { id: songId },
    select: { status: true, executionArn: true, userId: true },
  });

  if (song.status === "processed") return { status: "succeeded" };
  if (song.status === "failed" || song.status === "no credits") {
    return { status: "failed", reason: song.status };
  }
  if (song.status !== "processing" || !song.executionArn) {
    return { status: "processing" };
  }

  let sfnStatus: string | undefined;
  let output: string | undefined;
  try {
    const response = await sfnClient.send(
      new DescribeExecutionCommand({ executionArn: song.executionArn }),
    );
    sfnStatus = response.status;
    output = response.output;
  } catch (error) {
    console.error("[Poller] DescribeExecution failed:", error);
    return { status: "processing" };
  }

  if (sfnStatus === "SUCCEEDED") {
    let result: StepFunctionsOutput = {};
    try {
      result = JSON.parse(output ?? "{}") as StepFunctionsOutput;
    } catch {
      // handled by the missing s3_key check below
    }

    // A run that "succeeded" without audio is still a failed song.
    if (!result.s3_key) {
      console.error("[Poller] SUCCEEDED execution has no s3_key:", output);
      await failSong(songId, song.userId);
      return { status: "failed", reason: "missing audio" };
    }

    const s3Key = result.s3_key;
    const categories = result.categories ?? [];
    // The cover is optional: an empty string means it failed -> store null.
    let thumbnailS3Key: string | null = null;
    if (result.cover_image_s3_key) thumbnailS3Key = result.cover_image_s3_key;

    await db.$transaction(async (tx) => {
      const moved = await tx.song.updateMany({
        where: { id: songId, status: "processing" },
        data: {
          s3Key,
          thumbnailS3Key,
          status: "processed",
        },
      });
      // Only the poll that performed the transition attaches categories.
      if (moved.count === 1 && categories.length > 0) {
        await tx.song.update({
          where: { id: songId },
          data: {
            categories: {
              connectOrCreate: categories.map((name) => ({
                where: { name },
                create: { name },
              })),
            },
          },
        });
      }
    });

    return { status: "succeeded" };
  }

  if (sfnStatus === "FAILED" || sfnStatus === "TIMED_OUT" || sfnStatus === "ABORTED") {
    await failSong(songId, song.userId);
    return { status: "failed", reason: sfnStatus };
  }

  return { status: "processing" };
}
