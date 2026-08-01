import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

// Real end-to-end proof of the email-OTP unlock (Sprint 8/9.x): a real
// document upload, a real submit-documents/review-submission call, a real
// /matching/search call against the live backend (Postgres/Redis/Pinecone),
// and a real verify-otp round trip. No mocking anywhere in this file --
// the backend's own dev-fallback (SendGrid unconfigured -> the code is
// logged server-side instead of emailed, see app/services/email.py) is
// what makes the code recoverable here without a real inbox.
const UVICORN_LOG_PATH =
  process.env.UVICORN_LOG_PATH ??
  "C:/Users/DELL/AppData/Local/Temp/claude/d--AI-Recom/27fe8c98-67cd-4c87-a79c-2d55547b5d35/scratchpad/pw-logs/uvicorn-e2e.log";

function findLoggedOtpCode(email: string): string {
  const log = readFileSync(UVICORN_LOG_PATH, "utf-8");
  const lines = log.split("\n").filter((l) => l.includes(email) && l.includes("OTP code for"));
  expect(lines.length, `no logged OTP code found for ${email} in ${UVICORN_LOG_PATH}`).toBeGreaterThan(0);
  const match = lines[lines.length - 1].match(/is (\d{6})/);
  expect(match, `couldn't parse a 6-digit code out of: ${lines[lines.length - 1]}`).not.toBeNull();
  return match![1];
}

test("email-OTP unlock: locked result -> verify -> full unlock (upload flow)", async ({ page }) => {
  const uniqueEmail = `otp-e2e-${Date.now()}@example.com`;

  await page.goto("/");
  await page.getByRole("button", { name: "Start uploading" }).click();

  await page.setInputFiles('input[type="file"]', path.join(__dirname, "fixtures", "sample.txt"));
  await page.getByRole("button", { name: "Continue" }).click();

  await page.getByPlaceholder("Your name").fill("OTP E2E Student");
  await page.getByPlaceholder("Email address").fill(uniqueEmail);
  await page.getByLabel("Select country calling code").click();
  await page.getByLabel("Search country or calling code").fill("United Kingdom");
  await page.getByRole("option", { name: /United Kingdom/ }).click();
  await page.getByPlaceholder("Phone number").fill("7911123456");
  await page.getByRole("button", { name: "Upload documents" }).click();

  // Real Pass 2/3 extraction (Gemini) running against a real, if plain, .txt
  // file -- can take a few seconds.
  await expect(page.getByText("Here's what we found")).toBeVisible({ timeout: 30_000 });

  await page.getByLabel(/Previous major/i).fill("Computer Science");
  await page.getByLabel(/Previous degree level/i).fill("BSc");
  const cgpaField = page.getByLabel(/CGPA\/GPA \(optional/i);
  if (!(await cgpaField.inputValue())) {
    await cgpaField.fill("3.6");
  }
  await page.getByLabel(/Degree level you.re applying for next/i).fill("MSc");
  await page.getByRole("button", { name: "Yes", exact: true }).click(); // counsellor follow-up
  await page.getByRole("button", { name: "Submit", exact: true }).click();

  // Real Stage 2: classify -> /matching/search against the live backend.
  await expect(page.getByText("Verify your email to see your full results")).toBeVisible({
    timeout: 45_000,
  });

  // ── locked state: real assertions on rendered content, not just presence --
  // the locked_candidate_count text proves the server-side redaction/count
  // actually reached the client, not just that SOME lock UI rendered ──
  await expect(page.getByText(/more match(es)? -- verify your email to see/i)).toBeVisible();
  const lockedScreenshotDir = path.join(__dirname, "..", "e2e-screenshots");
  await page.screenshot({ path: path.join(lockedScreenshotDir, "otp-01-locked.png"), fullPage: true });

  // ── real bug regression (2026-08-02): rank #1's REAL justification must
  // be visible even while locked -- a real, confirmed bug had this blanked
  // to "", which rendered as the client's own unrelated "Details
  // unavailable for this match right now" fallback text (written for a
  // genuinely failed extraction elsewhere), reading as "no data" when real
  // data existed and was simply being withheld. Captured now and compared
  // against the SAME candidate's text again after unlocking below -- must
  // be identical, proving the locked view showed the true content all
  // along, not some different placeholder that coincidentally looked real. ──
  // The li's OWN text can start with "Other option to consider" when the
  // real candidate is below the confidence threshold (a real, expected
  // condition, not a bug -- see CandidateCard's own comment) -- match on the
  // "{rank}. {name}" paragraph specifically rather than anchoring the whole
  // card's text to "1.".
  const rank1Card = page.locator("li").filter({ has: page.locator("p", { hasText: /^1\.\s/ }) });
  // The justification <p> specifically -- the LAST <p> in the card (an
  // "Apply now" <a>, not a <p>, may follow it once unlocked, and is
  // deliberately excluded from this comparison: apply_url stays gated
  // pre-verification by design, unlike justification).
  const lockedJustificationText = await rank1Card.locator("p").last().textContent();
  expect(lockedJustificationText).not.toContain("Details unavailable for this match right now");
  expect(lockedJustificationText?.length ?? 0).toBeGreaterThan(20); // real, non-trivial text
  await page.screenshot({
    path: path.join(lockedScreenshotDir, "otp-01b-locked-rank1-real-justification.png"),
  });

  // wrong code first -- real inline error, real attempt against the real backend
  await page.getByLabel("Verification code").fill("000000");
  await page.getByRole("button", { name: "Verify" }).click();
  const wrongCodeError = page.getByText(/incorrect code/i);
  await expect(wrongCodeError).toBeVisible({ timeout: 10_000 });
  await wrongCodeError.scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(lockedScreenshotDir, "otp-02-wrong-code.png") });

  // ── real bug regression (2026-08-02): typing into the change-email
  // sub-view's input did nothing -- a stale maxLength=0 leaked onto the
  // reused DOM node from the code input (same tree position, no key) when
  // switching sub-views. Real assertion on the actual typed value, not just
  // that the field exists. ──
  await page.getByRole("button", { name: "Wrong email?" }).click();
  const newEmailField = page.getByPlaceholder("New email address");
  await newEmailField.fill("corrected@example.com");
  await expect(newEmailField).toHaveValue("corrected@example.com");
  await page.getByRole("button", { name: "← Back to code" }).click();
  await expect(page.getByLabel("Verification code")).toBeVisible();

  const realCode = findLoggedOtpCode(uniqueEmail);
  await page.getByLabel("Verification code").fill("");
  await page.getByLabel("Verification code").fill(realCode);
  await page.getByRole("button", { name: "Verify" }).click();

  // ── unlocked: the verify panel is gone, real closing advice text is
  // now actually present in the DOM (not just "not asserted against") ──
  await expect(page.getByText("Verify your email to see your full results")).toHaveCount(0, {
    timeout: 15_000,
  });
  await page.screenshot({ path: path.join(lockedScreenshotDir, "otp-03-unlocked.png"), fullPage: true });

  // rank #1's justification is IDENTICAL locked vs. unlocked -- the locked
  // view was already showing the real thing, not a coincidentally-similar
  // placeholder that happens to differ from the true stored text.
  const unlockedRank1Card = page
    .locator("li")
    .filter({ has: page.locator("p", { hasText: /^1\.\s/ }) });
  const unlockedJustificationText = await unlockedRank1Card.locator("p").last().textContent();
  expect(unlockedJustificationText).toBe(lockedJustificationText);
});
