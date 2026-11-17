import { getServerSession } from "next-auth";
import { notFound } from "next/navigation";

import { StudioWorkspace } from "@/components/studio/studio-workspace";
import { authOptions } from "@/lib/auth";

export const metadata = {
  title: "Startup Daily Studio",
  robots: { index: false, follow: false },
};

// Personal tool, not a Crowscap feature: no nav entry, and only the emails in
// CROWSCAP_STUDIO_OWNER_EMAILS (comma-separated) can open it. Everyone else
// gets a 404. The backend enforces the same list on every /studio route.
function studioOwners(): Set<string> {
  return new Set(
    (process.env.CROWSCAP_STUDIO_OWNER_EMAILS ?? "")
      .split(",")
      .map((email) => email.trim().toLowerCase())
      .filter(Boolean),
  );
}

export default async function StudioPage() {
  const session = await getServerSession(authOptions);
  const email = session?.user?.email?.trim().toLowerCase();
  if (!email || !studioOwners().has(email)) notFound();
  return <StudioWorkspace />;
}
