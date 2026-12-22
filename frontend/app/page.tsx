import { StudioWorkspace } from "@/components/studio/studio-workspace";

// Personal tool: the app only listens on 127.0.0.1, and the API proxy adds the
// shared STUDIO_ACCESS_KEY that the backend requires on every route.
export default function StudioPage() {
  return <StudioWorkspace />;
}
