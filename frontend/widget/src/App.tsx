import { useState } from "preact/hooks";
import { ChatFlow } from "./ChatFlow";
import { UploadFlow } from "./UploadFlow";

type Mode = "choose" | "chat" | "upload";

export function App() {
  const [mode, setMode] = useState<Mode>("choose");

  if (mode === "chat") return <ChatFlow />;
  if (mode === "upload") return <UploadFlow onBack={() => setMode("choose")} />;

  return (
    <div class="sgw-widget">
      <div class="sgw-choose-screen">
        <p>How would you like to get started?</p>
        <div class="sgw-choose-options">
          <button type="button" onClick={() => setMode("chat")}>
            Chat with us
          </button>
          <button type="button" onClick={() => setMode("upload")}>
            Upload your documents
          </button>
        </div>
      </div>
    </div>
  );
}
