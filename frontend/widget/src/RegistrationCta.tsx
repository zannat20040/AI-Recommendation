const REGISTRATION_URL = "https://shabujglobal.com/registration";

// Rendered as the final element after every real result (match or
// no_match) -- always shown, not conditional on anything in the result,
// so a student finishing either branch of MatchResults always sees a next
// step toward a human counsellor, not just a dead end after the AI's reply.
export function RegistrationCta() {
  return (
    <div class="tw:mt-4 tw:rounded-xl tw:border tw:border-widget-brand/30 tw:bg-widget-brand/5 tw:p-4 tw:text-center">
      <p class="tw:text-[13px] tw:font-semibold tw:text-widget-ink">
        Not sure how to move forward, or want more detailed guidance on your options? Get in
        touch with one of our counsellors directly.
      </p>
      <a
        href={REGISTRATION_URL}
        target="_blank"
        rel="noopener noreferrer"
        class="tw:mt-2.5 tw:inline-block tw:rounded-lg tw:bg-widget-navy-deep tw:px-5 tw:py-2.5 tw:text-[12.5px] tw:font-bold tw:text-white tw:no-underline tw:hover:bg-widget-primary"
      >
        Click here to connect with a counsellor
      </a>
    </div>
  );
}
