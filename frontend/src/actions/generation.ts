"use server";

// NOTE: every export of this file is a public server action callable from the
// browser. Only export functions that check the session themselves.

import { revalidatePath } from "next/cache";
import { requireSession } from "~/lib/session";
import { getPresignedUrl } from "~/lib/s3";
import { db } from "~/server/db";
import { env } from "~/env";

export interface GenerateRequest {
  prompt?: string;
  lyrics?: string;
  fullDescribedSong?: string;
  describedLyrics?: string;
  instrumental?: boolean;
}

// Must match the cap in lambda/lambda_generate_music.py.
const AUDIO_DURATION_SECONDS = 60;
const INFER_STEP = 60;
// One generation request produces one song per guidance scale.
const GUIDANCE_SCALES = [7.5, 15] as const;

type FastApiBody = {
  song_id: string;
  guidance_scale: number;
  audio_duration: number;
  infer_step: number;
  instrumental: boolean;
  full_described_song?: string;
  prompt?: string;
  lyrics?: string;
  described_lyrics?: string;
};

function buildModeFields(
  req: GenerateRequest,
): Pick<FastApiBody, "full_described_song" | "prompt" | "lyrics" | "described_lyrics"> | null {
  if (req.fullDescribedSong) return { full_described_song: req.fullDescribedSong };
  if (req.lyrics && req.prompt) return { lyrics: req.lyrics, prompt: req.prompt };
  if (req.describedLyrics && req.prompt)
    return { described_lyrics: req.describedLyrics, prompt: req.prompt };
  return null;
}

export async function generateSong(generateRequest: GenerateRequest) {
  const session = await requireSession();

  // Validate before creating any rows or touching credits.
  const modeFields = buildModeFields(generateRequest);
  if (!modeFields) {
    throw new Error("Invalid generation request: missing required fields");
  }

  for (const guidanceScale of GUIDANCE_SCALES) {
    await queueSong(generateRequest, modeFields, guidanceScale, session.user.id);
  }

  revalidatePath("/create");
}

async function queueSong(
  generateRequest: GenerateRequest,
  modeFields: NonNullable<ReturnType<typeof buildModeFields>>,
  guidanceScale: number,
  userId: string,
) {
  let title = "Untitled";
  if (generateRequest.describedLyrics) title = generateRequest.describedLyrics;
  if (generateRequest.fullDescribedSong) title = generateRequest.fullDescribedSong;
  title = title.charAt(0).toUpperCase() + title.slice(1);

  // Reserve one credit atomically. The conditional update makes it impossible
  // to go below zero even with concurrent requests.
  const reserved = await db.user.updateMany({
    where: { id: userId, credits: { gte: 1 } },
    data: { credits: { decrement: 1 } },
  });
  const hasCredit = reserved.count === 1;

  const song = await db.song.create({
    data: {
      userId,
      title,
      prompt: generateRequest.prompt,
      lyrics: generateRequest.lyrics,
      describedLyrics: generateRequest.describedLyrics,
      fullDescribedSong: generateRequest.fullDescribedSong,
      instrumental: generateRequest.instrumental,
      guidanceScale,
      inferStep: INFER_STEP,
      audioDuration: AUDIO_DURATION_SECONDS,
      status: hasCredit ? "queued" : "no credits",
    },
  });

  if (!hasCredit) return song;

  const body: FastApiBody = {
    song_id: song.id,
    guidance_scale: guidanceScale,
    audio_duration: AUDIO_DURATION_SECONDS,
    infer_step: INFER_STEP,
    instrumental: generateRequest.instrumental ?? false,
    ...modeFields,
  };

  let executionArn: string;
  try {
    const response = await fetch(`${env.FASTAPI_URL}/generate-async`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": env.FASTAPI_API_KEY,
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(15_000),
    });

    if (!response.ok) {
      throw new Error(`FastAPI error: ${response.status} ${response.statusText}`);
    }

    const data = (await response.json()) as { execution_arn: string };
    executionArn = data.execution_arn;
  } catch (error) {
    console.error("[queueSong] FastAPI call failed:", error);
    // Mark failed and give the reserved credit back.
    await db.$transaction([
      db.song.update({ where: { id: song.id }, data: { status: "failed" } }),
      db.user.update({
        where: { id: userId },
        data: { credits: { increment: 1 } },
      }),
    ]);
    throw error;
  }

  await db.song.update({
    where: { id: song.id },
    data: { executionArn, status: "processing" },
  });

  return song;
}

export async function getPlayUrl(songId: string) {
  const session = await requireSession();

  const song = await db.song.findUniqueOrThrow({
    where: {
      id: songId,
      OR: [{ userId: session.user.id }, { published: true }],
      s3Key: { not: null },
    },
    select: { s3Key: true },
  });

  await db.song.update({
    where: { id: songId },
    data: { listenCount: { increment: 1 } },
  });

  return await getPresignedUrl(song.s3Key!);
}
