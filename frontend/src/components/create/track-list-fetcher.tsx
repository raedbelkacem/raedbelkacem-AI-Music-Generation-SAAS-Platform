"use server";

import { getPresignedUrl } from "~/lib/s3";
import { requireSession } from "~/lib/session";
import { db } from "~/server/db";
import { TrackList } from "./track-list";

export default async function TrackListFetcher() {
  const session = await requireSession();

  const songs = await db.song.findMany({
    where: { userId: session.user.id },
    include: {
      user: {
        select: { name: true },
      },
    },
    orderBy: {
      createdAt: "desc",
    },
  });

  const songsWithThumbnails = await Promise.all(
    songs.map(async (song) => {
      const thumbnailUrl = song.thumbnailS3Key
        ? await getPresignedUrl(song.thumbnailS3Key)
        : null;

      return {
        id: song.id,
        title: song.title,
        createdAt: song.createdAt,
        instrumental: song.instrumental,
        prompt: song.prompt,
        lyrics: song.lyrics,
        describedLyrics: song.describedLyrics,
        fullDescribedSong: song.fullDescribedSong,
        thumbnailUrl,
        playUrl: null,
        status: song.status,
        createdByUserName: song.user?.name,
        published: song.published,
      };
    }),
  );

  return <TrackList tracks={songsWithThumbnails} />;
}