import { redirect } from "next/navigation";

// Payments (Polar customer portal) are disabled for now.
export default function Page() {
  redirect("/");
}
