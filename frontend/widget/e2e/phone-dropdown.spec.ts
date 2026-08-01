import { expect, test, type Page } from "@playwright/test";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCREENSHOT_DIR = path.join(__dirname, "..", "e2e-screenshots");

async function answerText(page: Page, value: string) {
  await page.getByPlaceholder("Type your answer...").fill(value);
  await page.getByRole("button", { name: "Send" }).click();
}

async function answerYesNo(page: Page, value: "Yes" | "No") {
  await page.getByRole("radio", { name: value }).click();
}

test("chat flow: phone code auto-selects from residence country, still overridable", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Start chatting" }).click();

  await answerText(page, "Phone E2E Student"); // name
  await answerText(page, "Computer Science"); // previous_major
  await answerText(page, "BSc"); // previous_degree_level
  await answerYesNo(page, "No"); // has_numeric_grade -> grade_descriptor path
  await answerText(page, "First Class Honours"); // grade_descriptor
  await answerText(page, "MSc"); // desired_degree_level
  await page.getByRole("button", { name: "Skip" }).click(); // desired_course
  await page.getByRole("button", { name: "Skip" }).click(); // preferred_countries
  await page.getByRole("button", { name: "Skip" }).click(); // budget_annual_gbp
  await answerYesNo(page, "No"); // scholarship_required
  await page.getByRole("button", { name: "Skip" }).click(); // intake_preference
  await answerYesNo(page, "No"); // has_english_test
  await answerYesNo(page, "Yes"); // previous_education_fully_english -> skips moi_accepted
  await page.getByRole("button", { name: "Skip" }).click(); // work_experience_years (optional, 0)
  await page.getByRole("button", { name: "Skip" }).click(); // nationality
  await answerText(page, "Bangladesh"); // current_residence_country -- drives auto-select below
  await page.getByRole("button", { name: "Skip" }).click(); // visa_rejection_history

  // ── contact_info: the dial code must already show +880 (Bangladesh),
  // auto-selected from the residence-country answer just given -- BEFORE
  // any manual interaction with the dropdown at all. ──
  const dialCodeButton = page.getByLabel("Select country calling code");
  await expect(dialCodeButton).toHaveText("+880");
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, "phone-01-auto-selected.png") });

  // ── override: search + pick a different country, confirming the
  // auto-selection is a real, changeable default, not a locked-in value ──
  await dialCodeButton.click();
  // Real regression coverage for a reported bug (2026-08-02): the
  // UNFILTERED list (no query typed yet) must actually show real options,
  // not just the post-filter result -- screenshot the list in this exact
  // state, before typing anything.
  await expect(page.getByRole("option").first()).toBeVisible();
  const unfilteredCount = await page.getByRole("option").count();
  expect(unfilteredCount).toBeGreaterThan(200); // real full list (245), not empty/truncated
  await page.screenshot({
    path: path.join(SCREENSHOT_DIR, "phone-01b-reopened-list-unfiltered.png"),
  });
  await page.getByLabel("Search country or calling code").fill("Canada");
  await page.getByRole("option", { name: /Canada/ }).click();
  await expect(dialCodeButton).toHaveText("+1");
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, "phone-02-overridden.png") });

  await page.getByPlaceholder("Email address").fill("phone-e2e@example.com");
  await page.getByPlaceholder("Phone number").fill("6041234567");
  await page.getByRole("button", { name: "Send" }).click();

  // Advances to the final yes/no question -- proves the combined
  // "+1 6041234567" phone was accepted, submission wasn't blocked.
  await expect(page.getByText("Would you like a counsellor to reach out")).toBeVisible();
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, "phone-03-advanced-past-contact.png") });
});

test("upload flow: phone code is manual-only and blocks submission until chosen", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Start uploading" }).click();

  await page.setInputFiles(
    'input[type="file"]',
    path.join(__dirname, "fixtures", "sample.txt"),
  );
  await page.getByRole("button", { name: "Continue" }).click();

  await page.getByPlaceholder("Your name").fill("Upload Phone E2E");
  await page.getByPlaceholder("Email address").fill("upload-phone-e2e@example.com");
  await page.getByPlaceholder("Phone number").fill("2012345678");

  // No country selected yet -- must block, with the exact real error message,
  // not silently proceed.
  await page.getByRole("button", { name: "Upload documents" }).click();
  await expect(page.getByText("Please select your phone's country code.")).toBeVisible();
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, "phone-04-upload-blocked.png") });

  // Still on the contact phase -- confirms the block actually prevented
  // the upload request from firing, not just a message shown alongside it.
  await expect(page.getByPlaceholder("Your name")).toBeVisible();

  await page.getByLabel("Select country calling code").click();
  await page.getByLabel("Search country or calling code").fill("United States");
  await page.getByRole("option", { name: /United States/ }).click();
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, "phone-05-upload-selected.png") });

  await page.getByRole("button", { name: "Upload documents" }).click();
  await expect(page.getByText("Analyzing your documents")).toBeVisible();
});
