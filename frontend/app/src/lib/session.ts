/**
 * The logged-in owner (contracts.md §6). The session cookie is HttpOnly, so pages never see it; they
 * ask the backend who is logged in.
 */
import { api } from "@/lib/api";

export type Me = {
  user: { name: string; email: string };
  business: {
    name: string;
    template: string;
    public_id: string;
    labels: Partial<Record<"resource" | "resource_plural" | "contact" | "booking" | "tenant", string>>;
  };
};

export type LoginResponse = { public_id: string; template: string };

export const getMe = (signal?: AbortSignal) => api<Me>("/api/me", { signal });

export type ProfileUpdate = {
  name?: string;
  current_password?: string;
  new_password?: string;
};

export const updateProfile = (body: ProfileUpdate) =>
  api<{ user: { name: string; email: string } }>("/api/me", { method: "PATCH", body });

export const login = (email: string, password: string) =>
  api<LoginResponse>("/api/login", { method: "POST", body: { email: email.trim(), password } });

export const logout = () => api<{ ok: boolean }>("/api/logout", { method: "POST" });

/**
 * Where to go after logging in. Only same-app paths are allowed, so a crafted `?next=` link can't
 * send the owner to another site. The browser's own URL parser decides, because it drops tabs and
 * line breaks: "/<tab>/evil.example" looks like a path and isn't one.
 */
export function safeNext(next: string | null, fallback = "/home"): string {
  if (!next?.startsWith("/")) return fallback;
  try {
    const url = new URL(next, window.location.origin);
    const path = url.pathname + url.search + url.hash;
    return url.origin === window.location.origin && !path.startsWith("//") ? path : fallback;
  } catch {
    return fallback;
  }
}
