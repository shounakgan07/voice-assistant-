import { classifyIntent } from "./intents";
import { extractEntities } from "./entities";

const ASK_DOCTOR = {
  "en-IN": "Sure — please tell me the doctor's name.",
  "hi-IN": "ठीक है — कृपया डॉक्टर का नाम बताएं।",
  "mr-IN": "ठीक आहे — कृपया डॉक्टरांचे नाव सांगा.",
};

const ASK_DATE_TIME = {
  "en-IN": "Got it. What day and time works for you?",
  "hi-IN": "ठीक है। आपको कौन सा दिन और समय सुविधाजनक रहेगा?",
  "mr-IN": "ठीक आहे. तुम्हाला कोणता दिवस आणि वेळ सोयीची आहे?",
};

const CONFIRM_APPOINTMENT = {
  "en-IN": (doctor, date, time) =>
    `Your appointment with Dr. ${doctor} on ${date} at ${time} is confirmed.`,
  "hi-IN": (doctor, date, time) =>
    `डॉ. ${doctor} के साथ आपकी अपॉइंटमेंट ${date}, ${time} बजे के लिए पक्की हो गई है।`,
  "mr-IN": (doctor, date, time) =>
    `डॉ. ${doctor} यांच्यासोबत तुमची अपॉइंटमेंट ${date}, ${time} वाजता निश्चित झाली आहे.`,
};

const FALLBACK = {
  "en-IN": "I'm sorry, I didn't understand that. Could you please repeat?",
  "hi-IN": "माफ़ कीजिए, मैं समझ नहीं पाया। क्या आप दोबारा बता सकते हैं?",
  "mr-IN": "माफ करा, मला ते समजले नाही. कृपया पुन्हा सांगू शकाल का?",
};

class ConversationManager {
  constructor() {
    this.reset();
  }

  reset() {
    this.pendingIntent = null;
    this.awaitingSlot = null;
    this.slots = {};
    this.history = [];
  }

  handleUtterance(transcript, language) {
    const entities = extractEntities(transcript, language);
    let intentId, confidence, responseText;

    if (this.pendingIntent === "appointment") {
      intentId = "appointment";
      confidence = 1;

      if (this.awaitingSlot === "doctor") {
        // If NER didn't catch "Dr. X" pattern, fall back to treating the
        // whole reply as the doctor's name — we just asked for it directly.
        this.slots.doctor = entities.doctor || transcript.trim();
      } else if (this.awaitingSlot === "datetime") {
        this.slots.date = entities.date || this.slots.date;
        this.slots.time = entities.time || this.slots.time;
      }

      responseText = this._nextStep(language);
    } else {
      const result = classifyIntent(transcript, language);

      if (!result) {
        intentId = "unknown";
        confidence = 0;
        responseText = FALLBACK[language];
      } else {
        intentId = result.intent.id;
        confidence = result.score;

        if (intentId === "appointment") {
          this.slots = { doctor: entities.doctor, date: entities.date, time: entities.time };
          responseText = this._nextStep(language);
        } else {
          responseText = result.intent.respond[language] || result.intent.respond["en-IN"];
        }
      }
    }

    const turn = { transcript, language, intentId, confidence, responseText, timestamp: new Date() };
    this.history.push(turn);
    return turn;
  }

  // Decides what to ask next (or confirms) based on which slots are filled.
  _nextStep(language) {
    if (!this.slots.doctor) {
      this.pendingIntent = "appointment";
      this.awaitingSlot = "doctor";
      return ASK_DOCTOR[language];
    }
    if (!this.slots.date || !this.slots.time) {
      this.pendingIntent = "appointment";
      this.awaitingSlot = "datetime";
      return ASK_DATE_TIME[language];
    }
    const confirmed = CONFIRM_APPOINTMENT[language](this.slots.doctor, this.slots.date, this.slots.time);
    this.pendingIntent = null;
    this.awaitingSlot = null;
    return confirmed;
  }
}

export const conversationManager = new ConversationManager();