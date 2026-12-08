/**
 * GET /api/generation/status/[songId]
 * Polled by the track list while a song is queued/processing.
 * Returns: { status: "processing" | "succeeded" | "failed", reason? }
 */

import { NextResponse, type NextRequest } from "next/server";
import { getOptionalSession } from "~/lib/session";
import { db } from "~/server/db";
import { pollSongStatus } from "~/server/generation-poller";

export async function GET(
  _req: NextRequest,
  { params }: { params: Promise<{ songId: string }> },
) {
  const { songId } = await params;

  const session = await getOptionalSession();
  if (!session) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  // Only the song's owner may poll (and thereby update) it.
  const owned = await db.song.findFirst({
    where: { id: songId, userId: session.user.id },
    select: { id: true },
  });
  if (!owned) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }

  try {
    const result = await pollSongStatus(songId);
    return NextResponse.json(result);
  } catch (error) {
    console.error("[Status API] Error:", error);
    return NextResponse.json(
      { error: "Failed to fetch song status" },
      { status: 500 },
    );
  }
}
