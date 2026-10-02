import { z } from "zod";
import { request } from "./client";
import { MeSchema } from "./admin-management";

export const authApi = {
  // RouteGuard (2026-08-04)
  me: () => request(MeSchema, "/admin-auth/me"),

  // Public (no session yet) -- whoever clicks the emailed link hits this.
  // A 400 (invalid/expired/already-used token) or 422 (weak new password)
  // surfaces as a real ApiError with the backend's own message.
  resetPassword: (token: string, newPassword: string) =>
    request(z.object({ ok: z.boolean() }), "/admin-auth/reset-password", {
      method: "POST",
      body: JSON.stringify({ token, new_password: newPassword }),
    }),

  // Public (no session yet) -- the login form's "Forgot password?" link.
  // Always resolves ok:true regardless of whether the email is real (the
  // backend never reveals which), so the UI copy must stay generic too --
  // never render this as confirmation an account with that email exists.
  forgotPassword: (email: string) =>
    request(z.object({ ok: z.boolean() }), "/admin-auth/forgot-password", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
};
