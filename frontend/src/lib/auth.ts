import { betterAuth } from "better-auth";
import { prismaAdapter } from "better-auth/adapters/prisma";
import { db } from "~/server/db";

// ── Polar payments disabled for local dev ──
// Re-enable by uncommenting and adding POLAR_ACCESS_TOKEN + POLAR_WEBHOOK_SECRET to .env

export const auth = betterAuth({
  database: prismaAdapter(db, {
    provider: "postgresql",
  }),
  emailAndPassword: {
    enabled: true,
  },
  plugins: [
    // polar plugin removed — re-add when deploying with payments
  ],
});
