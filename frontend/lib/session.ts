import { createHmac, timingSafeEqual } from "node:crypto";

// Sign-in for the online review page. Same format as backend/app/core/login.py:
// "<expiry unix seconds>.<first 32 hex of HMAC-SHA256(STUDIO_ACCESS_KEY, '<purpose>:<expiry>')>".
// Email links carry a "login" token; opening one sets a longer "session" cookie.

export const SESSION_COOKIE = "sd_session";
export const SESSION_DAYS = 60;

export function loginRequired(): boolean {
  return process.env.STUDIO_LOGIN_REQUIRED === "1";
}

function signature(purpose: string, exp: number): string {
  return createHmac("sha256", process.env.STUDIO_ACCESS_KEY ?? "").update(`${purpose}:${exp}`).digest("hex").slice(0, 32);
}

export function sign(purpose: string, days: number): string {
  const exp = Math.floor(Date.now() / 1000) + days * 86400;
  return `${exp}.${signature(purpose, exp)}`;
}

export function verify(purpose: string, token: string | undefined | null): boolean {
  if (!token || !process.env.STUDIO_ACCESS_KEY) return false;
  const [expText, sig] = token.split(".");
  const exp = Number(expText);
  if (!Number.isFinite(exp) || exp < Date.now() / 1000 || !sig) return false;
  const expected = Buffer.from(signature(purpose, exp));
  const given = Buffer.from(sig);
  return expected.length === given.length && timingSafeEqual(expected, given);
}
