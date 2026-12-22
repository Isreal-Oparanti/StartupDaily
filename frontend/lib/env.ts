import path from "node:path";

import { loadEnvConfig } from "@next/env";

// One .env at the repo root, shared with the backend. Next only reads frontend/.env
// on its own, and caches that, so reload explicitly from the parent folder.
loadEnvConfig(path.join(process.cwd(), ".."), process.env.NODE_ENV !== "production", undefined, true);
