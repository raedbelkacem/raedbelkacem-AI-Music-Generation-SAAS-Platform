"use server";

import { getOptionalSession } from "~/lib/session";
import { db } from "~/server/db";

export async function Credits() {
  // Rendered inside the sidebar: show nothing when signed out, don't redirect.
  const session = await getOptionalSession();
  if (!session) return null;

  const user = await db.user.findUniqueOrThrow({
    where: { id: session.user.id },
    select: { credits: true },
  });

  return (
    <>
      <p className="font-semibold">{user.credits}</p>
      <p className="text-muted-foreground">Credits</p>
    </>
  );
}