const REGISTRATION_URL = "https://shabujglobal.com/registration";

// Rendered as the final element after every real result (match or
// no_match) -- always shown, not conditional on anything in the result,
// so a student finishing either branch of MatchResults always sees a next
// step toward a human counsellor, not just a dead end after the AI's reply.
export function RegistrationCta() {
  return (
    <p class="tw:mt-3 tw:text-[13px] tw:leading-relaxed tw:text-widget-ink-muted">
      Not sure how to move forward, or want more detailed guidance on your options? Get in touch
      with one of our counsellors directly —{" "}
      <a
        href={REGISTRATION_URL}
        target="_blank"
        rel="noopener noreferrer"
        class="tw:font-bold tw:uppercase tw:tracking-wide tw:text-widget-primary tw:underline tw:hover:text-widget-primary-tint"
      >
        click here to connect
      </a>
      .
    </p>
  );
}
