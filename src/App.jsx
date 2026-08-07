import { useState } from "react";
import { DEFAULT_LANGUAGE } from "./config/languages";
import { useSpeechRecognition } from "./hooks/useSpeechRecognition";
import { useSpeechSynthesis } from "./hooks/useSpeechSynthesis";
import { exportAsJSON, exportAsText } from "./utils/exportSession";
import LanguageSelector from "./components/LanguageSelector";
import MicButton from "./components/MicButton";
import ChatWindow from "./components/ChatWindow";
import ConversationHistory from "./components/ConversationHistory";
import AudioVisualizer from "./components/AudioVisualizer";
import AnalyticsPanel from "./components/AnalyticsPanel";
import TextInputBar from "./components/TextInputBar";
import SettingsPanel from "./components/SettingsPanel";
import "./App.css";

const TABS = ["Chat", "History", "Analytics", "Settings"];
let messageIdCounter = 0;

export default function App() {
  const [language, setLanguage] = useState(DEFAULT_LANGUAGE); // user preference hint
  const [messages, setMessages] = useState([]);
  const [history, setHistory] = useState([]);
  const [textInput, setTextInput] = useState("");
  const [activeTab, setActiveTab] = useState("Chat");
  const [status, setStatus] = useState("idle"); // idle | recording | processing | complete
  const [settings, setSettings] = useState({
    confidenceThreshold: 0.2,
    autoRestart: false,
    speechRate: 1,
  });

  

  const { playResponseAudio } = useSpeechSynthesis();

  const pushMessage = (role, text) => {
    setMessages((prev) => [
      ...prev,
      { id: messageIdCounter++, role, text, timestamp: new Date() },
    ]);
  };

  const {
  isRecording,
  isTranscribing,
  isResponding,
  error,
  startRecording,
  stopAndTranscribe,
  fetchResponse,
  isSupported,
} = useSpeechRecognition();

const processRecording = async () => {
  setStatus("processing");

  const sttResult = await stopAndTranscribe();
  if (!sttResult || !sttResult.transcript.trim()) {
    setStatus("idle");
    return;
  }
  pushMessage("user", sttResult.transcript);

  const responseResult = await fetchResponse(
    sttResult.transcript,
    sttResult.detected_language
  );

  if (responseResult) {
    pushMessage("assistant", responseResult.response);
    playResponseAudio(responseResult.audio_base64);

    const turn = {
      transcript: sttResult.transcript,
      language: sttResult.detected_language,
      intentId: "llm_response",
      confidence: 1,
      responseText: responseResult.response,
      timestamp: new Date(),
    };
    setHistory((prev) => [...prev, turn]);
  }

  setStatus("complete");
  if (settings.autoRestart) {
    setTimeout(async () => {
      setStatus("recording");
      await startRecording(processRecording);
    }, 800);
  } else {
    setTimeout(() => setStatus("idle"), 1500);
  }
};
const handleTextSend = async (text) => {
  setTextInput("");
  pushMessage("user", text);
  setStatus("processing");

  const responseResult = await fetchResponse(text, language);

  if (responseResult) {
    pushMessage("assistant", responseResult.response);
    playResponseAudio(responseResult.audio_base64);

    const turn = {
      transcript: text,
      language,
      intentId: "llm_response",
      confidence: 1,
      responseText: responseResult.response,
      timestamp: new Date(),
    };
    setHistory((prev) => [...prev, turn]);
  }

  setStatus("idle");
};

const handleMicClick = async () => {
  if (isRecording) {
    await processRecording();
  } else {
    setStatus("recording");
    await startRecording(processRecording);
  }
};

  const handleLanguageChange = (newLang) => {
    if (isRecording) return; // avoid switching mid-recording
    setLanguage(newLang);
  };

  const handleResetConversation = () => {
    setMessages([]);
    setHistory([]);
  };

  return (
    <div className="app-container">
      <header className="app-header">
        <h1>Voice Assistant — Prototype</h1>
        <p className="subtitle">Local STT · Local LLM · Local TTS — fully offline</p>
      </header>

      {!isSupported && (
        <div className="warning-banner">
          Microphone recording isn't supported in this browser.
        </div>
      )}

      <nav className="tab-bar">
        {TABS.map((tab) => (
          <button
            key={tab}
            className={`tab-button ${activeTab === tab ? "active" : ""}`}
            onClick={() => setActiveTab(tab)}
          >
            {tab}
          </button>
        ))}
      </nav>

      <main className="app-main">
        {activeTab === "Chat" && (
          <>
            <div className="controls-row">
              <LanguageSelector
                language={language}
                onChange={handleLanguageChange}
                disabled={isRecording}
              />
              <button className="reset-button" onClick={handleResetConversation}>
                Reset Conversation
              </button>
            </div>

            {error && <div className="error-banner">Error: {error}</div>}

            <ChatWindow messages={messages} isTyping={isResponding} />

            <TextInputBar
  text={textInput}
  onTextChange={setTextInput}
  onSend={handleTextSend}
  disabled={isRecording || status === "processing"}
  micSlot={
    <MicButton
      isListening={isRecording}
      status={status}
      onClick={handleMicClick}
      disabled={!isSupported}
      compact
    />
  }
/>

<div className="chat-input-bar">
  <AudioVisualizer isListening={isRecording} />
  <div className="status-indicator">
    <span className={`status-dot ${status}`} />
    <span className="status-text">
      {status === "recording" && "Recording"}
      {status === "processing" && "Processing"}
      {status === "complete" && "Complete"}
      {status === "idle" && "Idle"}
    </span>
  </div>
</div>
          </>
        )}

        {activeTab === "History" && (
          <>
            <div className="export-row">
              <button className="export-button" onClick={() => exportAsJSON(history)}>
                Export as JSON
              </button>
              <button className="export-button" onClick={() => exportAsText(history)}>
                Export as Text
              </button>
            </div>
            <ConversationHistory history={history} />
          </>
        )}

        {activeTab === "Analytics" && <AnalyticsPanel history={history} />}

        {activeTab === "Settings" && (
          <SettingsPanel settings={settings} onChange={setSettings} />
        )}
      </main>

      <footer className="app-footer">
        Fully local pipeline — audio never leaves this machine.
      </footer>
    </div>
  );
}