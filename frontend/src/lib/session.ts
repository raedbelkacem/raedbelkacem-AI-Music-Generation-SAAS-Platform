import { auth } from "~/lib/auth";
import { headers } from "next/headers";
import { redirect } from "next/navigation";

export type AuthUser = {
  id: string;
  name?: string | null;
  email?: string | null;
  image?: string | null;
};

export type AuthSession = {
  user: AuthUser;
  session: Record<string, unknown>;
};

/** Session or null — for components that should simply render nothing when signed out. */
export async function getOptionalSession(): Promise<AuthSession | null> {
  const session = await auth.api.getSession({
    headers: await headers(),
  });
  return (session as AuthSession | null) ?? null;
}

/** Session or redirect to sign-in — for pages and server actions. */
export async function requireSession(): Promise<AuthSession> {
  const session = await getOptionalSession();
  if (!session) redirect("/auth/sign-in");
  return session;
}