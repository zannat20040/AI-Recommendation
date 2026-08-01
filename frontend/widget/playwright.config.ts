import { defineConfig } from "@playwright/test";

// Real end-to-end verification of both Sprint 8/9.x features (phone
// country-code dropdown, email-OTP unlock) against a real running backend
// (Postgres/Redis/the actual /matching/search route) and the real widget
// dev server -- neither is started by this config; both must already be
// running (see this session's own manual verification notes) since the OTP
// flow specifically needs the real dev-fallback code logged by
// app/services/email.py, which only a real backend process produces.
export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  use: {
    baseURL: "http://localhost:5173",
    screenshot: "only-on-failure",
  },
  reporter: [["list"]],
});
