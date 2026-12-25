import { NextRequest, NextResponse } from "next/server";

import "@/lib/env";
import { SESSION_COOKIE, loginRequired, verify } from "@/lib/session";

const BACKEND_URL = (process.env.STUDIO_BACKEND_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");

// Forwards /api/backend/<path> to the studio API at /api/v1/<path>, adding the
// shared access key so the browser never sees it.
async function proxy(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const accessKey = process.env.STUDIO_ACCESS_KEY;
  if (!accessKey) {
    return NextResponse.json({ detail: "STUDIO_ACCESS_KEY is not set. Run setup.bat." }, { status: 500 });
  }

  // Refuse requests started by other websites open in the same browser.
  // (Compare hosts: in dev, nextUrl reports "localhost" even when the page is 127.0.0.1.)
  const origin = request.headers.get("origin");
  if (origin && new URL(origin).host !== request.headers.get("host")) {
    return NextResponse.json({ detail: "Cross-site request refused." }, { status: 403 });
  }

  // Online, the page is only for the owner: they sign in by opening a link from the email.
  if (loginRequired() && !verify("session", request.cookies.get(SESSION_COOKIE)?.value)) {
    return NextResponse.json(
      { detail: "Please sign in: open the link in your latest Startup Daily email." },
      { status: 401 },
    );
  }

  const { path } = await context.params;
  const target = new URL(`${BACKEND_URL}/api/v1/${path.join("/")}${request.nextUrl.search}`);
  const body = request.method === "GET" || request.method === "HEAD" ? undefined : await request.arrayBuffer();
  const contentType = request.headers.get("content-type");
  const range = request.headers.get("range");

  let response: Response;
  try {
    response = await fetch(target, {
      method: request.method,
      headers: {
        Accept: "application/json",
        "X-Studio-Key": accessKey,
        ...(body && contentType ? { "Content-Type": contentType } : {}),
        ...(range ? { Range: range } : {}),
      },
      body,
      cache: "no-store",
    });
  } catch {
    return NextResponse.json(
      { detail: "Can't reach the studio backend on port 8000. Is its window still open?" },
      { status: 503 },
    );
  }

  const responseType = response.headers.get("content-type") ?? "application/json";
  if (/^(video|audio|image)\//.test(responseType)) {
    // Stream media and pass range headers through so the player can seek.
    const headers = new Headers({ "Content-Type": responseType });
    for (const name of ["content-length", "content-range", "accept-ranges", "etag", "last-modified"]) {
      const value = response.headers.get(name);
      if (value) headers.set(name, value);
    }
    return new NextResponse(response.body, { status: response.status, headers });
  }

  const text = await response.text();
  if (!responseType.includes("application/json")) {
    return NextResponse.json({ detail: text.trim() || "Unexpected response from the backend." }, { status: response.status });
  }
  return new NextResponse(text, { status: response.status, headers: { "Content-Type": responseType } });
}

export const GET = proxy;
export const POST = proxy;
