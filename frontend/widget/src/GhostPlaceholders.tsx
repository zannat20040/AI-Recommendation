// Email-OTP unlock (Sprint 8/9.x): a real server-side gate (see
// otp.redact_for_lock on the backend) -- the content below this point was
// NEVER sent to the browser while locked, so this renders inert placeholder
// shapes (a greeked-text skeleton), not a CSS blur() over real data. A CSS
// blur would require the real text to already be in the DOM/network
// response, which is exactly what the server-side gate exists to prevent.
export function GhostCandidateCard() {
  return (
    <li class="tw:rounded-lg tw:border tw:border-dashed tw:border-widget-ink/10 tw:bg-widget-ink/2 tw:p-3" aria-hidden="true">
      <div class="tw:h-3.5 tw:w-2/3 tw:rounded tw:bg-widget-ink/15 tw:blur-[3px]" />
      <div class="tw:mt-2 tw:h-2.5 tw:w-1/3 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:mt-2 tw:h-2.5 tw:w-full tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:mt-1.5 tw:h-2.5 tw:w-4/5 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
    </li>
  );
}

export function GhostAdviceBlock() {
  return (
    <div class="tw:mt-3 tw:space-y-1.5" aria-hidden="true">
      <div class="tw:h-2.5 tw:w-full tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:h-2.5 tw:w-5/6 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:h-2.5 tw:w-2/3 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
    </div>
  );
}
