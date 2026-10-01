import { PhoneCountrySelect } from "./PhoneCountrySelect";

// Contact phase (name/email/phone) uses a slightly larger radius/padding
// than the review screen's fields per the reference design -- its own
// constant rather than reusing FIELD_INPUT_CLASSES, since that one matches
// the review screen's inputs exactly (10px radius, 14px/12px padding) and
// isn't meant to double as the contact screen's (11px radius, 16px/13px).
const CONTACT_INPUT_CLASSES =
  "tw:w-full tw:box-border tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface";

export function UploadContactStep({
  name,
  onNameChange,
  email,
  onEmailChange,
  phone,
  onPhoneChange,
  phoneCountry,
  onPhoneCountryChange,
  error,
  onSubmit,
}: {
  name: string;
  onNameChange: (value: string) => void;
  email: string;
  onEmailChange: (value: string) => void;
  phone: string;
  onPhoneChange: (value: string) => void;
  phoneCountry: string | null;
  onPhoneCountryChange: (iso2: string) => void;
  error: string | null;
  onSubmit: (event: Event) => void;
}) {
  return (
    <form onSubmit={onSubmit} class="tw:flex tw:flex-col tw:gap-[14px]">
      <div>
        <div class="tw:text-base tw:font-bold tw:tracking-[-0.02em] tw:text-[#0C1730]">Almost there — where should we send your matches?</div>
        <div class="tw:mt-[5px] tw:text-[12.5px] tw:text-widget-ink-faint">We only use this to share your results and follow up if you ask us to.</div>
      </div>
      <div class="tw:grid tw:gap-[10px]" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))" }}>
        <label class="tw:flex tw:flex-col tw:gap-[6px]">
          <span class="tw:text-[10.5px] tw:font-semibold tw:tracking-[0.09em] tw:uppercase tw:text-widget-ink-subtle">Your name</span>
          <input autofocus value={name} onInput={(e) => onNameChange((e.target as HTMLInputElement).value)} placeholder="Rafi Ahmed" maxLength={255} class={CONTACT_INPUT_CLASSES} />
        </label>
        <label class="tw:flex tw:flex-col tw:gap-[6px]">
          <span class="tw:text-[10.5px] tw:font-semibold tw:tracking-[0.09em] tw:uppercase tw:text-widget-ink-subtle">Phone</span>
          <div class="tw:flex tw:gap-2">
            <PhoneCountrySelect value={phoneCountry} onChange={(c) => onPhoneCountryChange(c.iso2)} />
            <input type="tel" value={phone} onInput={(e) => onPhoneChange((e.target as HTMLInputElement).value)} placeholder="+880 1XXX XXXXXX" class={`${CONTACT_INPUT_CLASSES} tw:min-w-0 tw:flex-1`} />
          </div>
        </label>
      </div>
      <label class="tw:flex tw:flex-col tw:gap-[6px]">
        <span class="tw:text-[10.5px] tw:font-semibold tw:tracking-[0.09em] tw:uppercase tw:text-widget-ink-subtle">Email address</span>
        <input type="email" value={email} onInput={(e) => onEmailChange((e.target as HTMLInputElement).value)} placeholder="you@example.com" class={CONTACT_INPUT_CLASSES} />
      </label>
      {error && (
        <div class="tw:rounded-[10px] tw:border tw:border-widget-error/25 tw:bg-widget-error-bg tw:px-[14px] tw:py-2.5 tw:text-[12.5px] tw:font-medium tw:leading-[1.5] tw:text-widget-error-tint">
          {error}
        </div>
      )}
      <button type="submit" class="tw:h-[42px] tw:rounded-lg tw:border-0 tw:bg-widget-navy-deep tw:text-[13.5px] tw:font-semibold tw:text-white tw:cursor-pointer tw:hover:bg-widget-primary">Upload and analyse</button>
    </form>
  );
}
