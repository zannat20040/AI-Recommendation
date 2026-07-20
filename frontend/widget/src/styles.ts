// Injected via a <style> tag on mount (main.tsx) rather than a separate CSS
// file, so the widget stays a genuine single <script> embed.
export const WIDGET_STYLES = `
.sgw-widget {
  font-family: system-ui, -apple-system, sans-serif;
  max-width: 420px;
  border: 1px solid #d9dde3;
  border-radius: 12px;
  overflow: hidden;
  background: #fff;
  color: #1a1a1a;
  display: flex;
  flex-direction: column;
}
.sgw-transcript {
  padding: 12px;
  max-height: 420px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.sgw-bubble {
  padding: 8px 12px;
  border-radius: 12px;
  max-width: 85%;
  line-height: 1.4;
  font-size: 14px;
}
.sgw-bubble-bot {
  background: #f0f2f5;
  align-self: flex-start;
}
.sgw-bubble-user {
  background: #2563eb;
  color: #fff;
  align-self: flex-end;
}
.sgw-bubble-error {
  background: #fde8e8;
  color: #9b1c1c;
}
.sgw-bubble ul {
  margin: 4px 0 0;
  padding-left: 18px;
}
.sgw-input-area {
  border-top: 1px solid #d9dde3;
  padding: 10px 12px;
}
.sgw-input-area form {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.sgw-input-area input {
  flex: 1;
  padding: 8px 10px;
  border: 1px solid #d9dde3;
  border-radius: 8px;
  font-size: 14px;
}
.sgw-input-area button {
  padding: 8px 12px;
  border: none;
  border-radius: 8px;
  background: #2563eb;
  color: #fff;
  font-size: 13px;
  cursor: pointer;
}
.sgw-input-area button[type="button"] {
  background: #e5e7eb;
  color: #1a1a1a;
}
.sgw-choice-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.sgw-input-error {
  color: #9b1c1c;
  font-size: 12px;
  margin: 6px 0 0;
}

/* entry-choice screen */
.sgw-choose-screen {
  padding: 20px 16px;
  text-align: center;
}
.sgw-choose-options {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 12px;
}
.sgw-choose-options button {
  padding: 10px 12px;
  border: 1px solid #d9dde3;
  border-radius: 8px;
  background: #2563eb;
  color: #fff;
  font-size: 14px;
  cursor: pointer;
}
.sgw-choose-options button:last-child {
  background: #fff;
  color: #2563eb;
}

/* document-upload flow */
.sgw-upload-header {
  padding: 8px 12px 0;
}
.sgw-back-link {
  border: none;
  background: none;
  color: #2563eb;
  font-size: 13px;
  cursor: pointer;
  padding: 0;
}
.sgw-upload-body {
  padding: 12px 16px 16px;
  max-height: 480px;
  overflow-y: auto;
}
.sgw-upload-body > form,
.sgw-upload-body > p {
  margin: 0 0 10px;
}
.sgw-upload-body input[type="text"],
.sgw-upload-body input[type="email"],
.sgw-upload-body input[type="tel"],
.sgw-upload-body input[type="number"],
.sgw-upload-body input:not([type]),
.sgw-upload-body select {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid #d9dde3;
  border-radius: 8px;
  font-size: 14px;
  margin-top: 4px;
}
.sgw-upload-body form > *:not(:last-child) {
  margin-bottom: 10px;
}
.sgw-upload-body button[type="submit"],
.sgw-upload-body button[type="button"]:not(.sgw-back-link, .sgw-file-list button) {
  padding: 9px 14px;
  border: none;
  border-radius: 8px;
  background: #2563eb;
  color: #fff;
  font-size: 14px;
  cursor: pointer;
}
.sgw-upload-body button:disabled {
  background: #9ca3af;
  cursor: not-allowed;
}
.sgw-file-list {
  list-style: none;
  margin: 8px 0;
  padding: 0;
}
.sgw-file-list li {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 4px 8px;
  background: #f0f2f5;
  border-radius: 6px;
  margin-bottom: 4px;
  font-size: 13px;
}
.sgw-file-list button {
  border: none;
  background: none;
  color: #9b1c1c;
  cursor: pointer;
  font-size: 16px;
  line-height: 1;
  padding: 0 4px;
}
.sgw-consent-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}
.sgw-consent-row input[type="checkbox"] {
  width: auto;
  margin: 0;
}
.sgw-consent-hint {
  font-size: 12px;
  color: #6b7280;
  margin: 2px 0 0;
}
.sgw-review-form label {
  display: block;
  font-size: 13px;
  font-weight: 500;
  color: #374151;
}
.sgw-review-form hr {
  border: none;
  border-top: 1px solid #d9dde3;
  margin: 14px 0;
}
.sgw-source-tag {
  display: inline-block;
  border: 1px solid #bbf7d0;
  background: #f0fdf4;
  color: #166534;
  border-radius: 999px;
  padding: 1px 7px;
  font-size: 10px;
  font-weight: 400;
  margin-left: 4px;
}
.sgw-source-tag-conflict {
  border-color: #fde68a;
  background: #fffbeb;
  color: #92400e;
}
`;
