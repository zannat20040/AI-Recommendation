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
`;
