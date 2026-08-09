"""HTML/text email templates for the widget's email-OTP unlock and the
admin panel's password-reset email.

HTML template (2026-08-02): fully inline-styled, table-based layout --
email clients (Gmail webmail strips <head>/<style> in many contexts,
Outlook desktop renders via Word's engine) don't reliably support external
CSS, so every rule lives on the element itself, same discipline as any
transactional-email template regardless of provider. Colors match the
widget/admin panel's real, CURRENT "Indigo Nightshift" tokens
(frontend/widget/src/tailwind.css's own --color-widget-primary/-brand --
NOT docs/design-tokens.md's emerald/brass palette, which that file's own
comment says this scheme already superseded on the admin panel). Outfit/
Plus Jakarta Sans (the widget's own fonts) are NOT loaded here -- web fonts
are unreliably supported in email HTML (most clients ignore @font-face/
<link>), so this uses a plain system-font stack instead of risking a
broken/inconsistent render; a system stack is the standard, safe choice for
transactional email, not a compromise specific to this project.
"""

_FONT_STACK = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
_INDIGO = "#696cff"  # --color-widget-primary
_CYAN = "#00cfe8"  # --color-widget-brand
_INK = "#1c2321"  # near-black body text -- email needs LIGHT-background
# contrast, not the widget's own light-on-dark #e4e4f0 (see this file's own
# docstring: an email is read on a white canvas, not the widget's dark shell)
_INK_MUTED = "#6b7280"


def _render_otp_email_html(code: str, expiry_minutes: int) -> str:
    return f"""\
<!doctype html>
<html>
  <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:{_FONT_STACK};">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7;padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="480" cellpadding="0" cellspacing="0" style="max-width:480px;width:100%;background-color:#ffffff;border-radius:16px;border:1px solid #e5e7eb;overflow:hidden;">
            <tr>
              <td style="background-color:{_INDIGO};padding:22px 32px;">
                <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background-color:{_CYAN};margin-right:9px;vertical-align:middle;"></span>
                <span style="font-size:17px;font-weight:800;color:#ffffff;letter-spacing:-0.2px;vertical-align:middle;">ShabujGlobal</span>
              </td>
            </tr>
            <tr>
              <td style="padding:36px 32px 8px 32px;">
                <p style="margin:0 0 4px 0;font-size:13px;font-weight:700;color:{_INK_MUTED};text-transform:uppercase;letter-spacing:0.6px;">
                  Verification code
                </p>
                <p style="margin:0;font-size:15px;line-height:1.55;color:{_INK};">
                  Enter this code to unlock your full university recommendation.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:20px 32px;">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#eef0ff;border:1px solid #d7d9ff;border-radius:12px;">
                  <tr>
                    <td align="center" style="padding:22px 16px;">
                      <span style="font-family:'Courier New',Courier,monospace;font-size:36px;font-weight:700;letter-spacing:10px;color:{_INDIGO};">
                        {code}
                      </span>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
            <tr>
              <td style="padding:0 32px 32px 32px;">
                <p style="margin:0 0 14px 0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  This code expires in {expiry_minutes} minutes.
                </p>
                <p style="margin:0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  If you didn't request this, you can safely ignore this email.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:18px 32px;background-color:#fafafa;border-top:1px solid #eeeeee;">
                <p style="margin:0;font-size:12px;color:#9ca3af;">
                  ShabujGlobal &mdash; university recommendations, matched to your profile.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def _render_otp_email_text(code: str, expiry_minutes: int) -> str:
    # Plain-text MUST ship alongside the html field (Resend's own convention,
    # some clients/screen readers render this instead) -- kept as its own
    # function so the html/text pair can't drift out of sync silently.
    return (
        f"Your verification code is {code}. It expires in {expiry_minutes} minutes. "
        "If you didn't request this, you can ignore this email."
    )


_RESET_INDIGO_BUTTON_STYLE = (
    f"display:inline-block;background-color:{_INDIGO};color:#ffffff;"
    "font-size:14px;font-weight:700;text-decoration:none;padding:13px 28px;"
    "border-radius:9px;"
)


def _render_password_reset_email_html(reset_url: str, expiry_minutes: int) -> str:
    return f"""\
<!doctype html>
<html>
  <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:{_FONT_STACK};">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7;padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="480" cellpadding="0" cellspacing="0" style="max-width:480px;width:100%;background-color:#ffffff;border-radius:16px;border:1px solid #e5e7eb;overflow:hidden;">
            <tr>
              <td style="background-color:{_INDIGO};padding:22px 32px;">
                <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background-color:{_CYAN};margin-right:9px;vertical-align:middle;"></span>
                <span style="font-size:17px;font-weight:800;color:#ffffff;letter-spacing:-0.2px;vertical-align:middle;">ShabujGlobal</span>
              </td>
            </tr>
            <tr>
              <td style="padding:36px 32px 8px 32px;">
                <p style="margin:0 0 4px 0;font-size:13px;font-weight:700;color:{_INK_MUTED};text-transform:uppercase;letter-spacing:0.6px;">
                  Password reset
                </p>
                <p style="margin:0;font-size:15px;line-height:1.55;color:{_INK};">
                  Someone requested a password reset for your ShabujGlobal admin account. Click below to choose a new password.
                </p>
              </td>
            </tr>
            <tr>
              <td align="center" style="padding:26px 32px;">
                <a href="{reset_url}" style="{_RESET_INDIGO_BUTTON_STYLE}">Reset password</a>
              </td>
            </tr>
            <tr>
              <td style="padding:0 32px 32px 32px;">
                <p style="margin:0 0 14px 0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  This link expires in {expiry_minutes} minutes and can only be used once.
                </p>
                <p style="margin:0;font-size:13.5px;line-height:1.6;color:{_INK_MUTED};">
                  If you didn't request this, you can safely ignore this email -- your password won't change unless you click the button above.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:18px 32px;background-color:#fafafa;border-top:1px solid #eeeeee;">
                <p style="margin:0;font-size:12px;color:#9ca3af;">
                  ShabujGlobal &mdash; admin panel.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def _render_password_reset_email_text(reset_url: str, expiry_minutes: int) -> str:
    return (
        f"A password reset was requested for your ShabujGlobal admin account. "
        f"Open this link to choose a new password: {reset_url} . "
        f"It expires in {expiry_minutes} minutes and can only be used once. "
        "If you didn't request this, you can ignore this email."
    )
