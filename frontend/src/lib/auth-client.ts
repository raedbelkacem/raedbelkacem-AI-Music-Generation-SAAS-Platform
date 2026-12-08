import { createAuthClient } from "better-auth/react";

// Polar payments are disabled; re-add `polarClient()` to plugins when
// the polar server plugin in lib/auth.ts is re-enabled.
export const authClient = createAuthClient();
