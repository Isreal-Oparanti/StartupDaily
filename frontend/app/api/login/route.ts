import { NextRequest, NextResponse } from "next/server";

import "@/lib/env";
import { SESSION_COOKIE, SESSION_DAYS, sign, verify } from "@/lib/session";

// Email links land here: /api/login?t=<token>&next=/review/<id>. A valid token sets the
// session cookie and goes on to the page; anything else explains how to get in.
export async function GET(request: NextRequest) {
  const token = request.nextUrl.searchParams.get("t");
  const next = request.nextUrl.searchParams.get("next") ?? "/review";
  const target = next.startsWith("/review") ? next : "/review";
  const base = process.env.PUBLIC_URL?.replace(/\/$/, "") || request.nextUrl.origin;

  if (!verify("login", token)) {
    return new NextResponse(
      "<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>" +
        "<body style='font-family:system-ui;padding:32px;max-width:480px;margin:auto'>" +
        "<h2>This link has expired</h2><p>Open the link in your latest Startup Daily email; links work for 14 days.</p></body>",
      { status: 401, headers: { "Content-Type": "text/html; charset=utf-8" } },
    );
  }
  const response = NextResponse.redirect(`${base}${target}`);
  response.cookies.set(SESSION_COOKIE, sign("session", SESSION_DAYS), {
    httpOnly: true,
    secure: base.startsWith("https://"),
    sameSite: "lax",
    path: "/",
    maxAge: SESSION_DAYS * 86400,
  });
  return response;
}
