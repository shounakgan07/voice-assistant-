// Confidence-scored intent classifier.
// Instead of "first keyword match wins," every intent is scored against
// the transcript (matchedKeywords / totalKeywords for that language),
// and the highest-scoring intent above the confidence threshold wins.
// This is the rule-based stand-in for a real NLU/LLM classifier.

const MIN_CONFIDENCE = 0.2;

export const INTENTS = [
  {
    id: "greeting",
    keywords: {
      "en-IN": ["hello", "hi", "hey", "good morning"],
      "hi-IN": ["नमस्ते", "हैलो", "हाय"],
      "mr-IN": ["नमस्कार", "हॅलो"],
    },
    respond: {
      "en-IN": "Hello! I'm your voice assistant. How can I help you today?",
      "hi-IN": "नमस्ते! मैं आपका वॉइस असिस्टेंट हूं। मैं आपकी कैसे मदद कर सकता हूं?",
      "mr-IN": "नमस्कार! मी तुमचा व्हॉइस असिस्टंट आहे. मी तुम्हाला कशी मदत करू शकतो?",
    },
  },
  {
    id: "appointment",
    requiresSlots: ["doctor", "date"],
    keywords: {
      "en-IN": ["appointment", "book", "schedule", "slot"],
      "hi-IN": ["अपॉइंटमेंट", "बुक", "समय", "शेड्यूल"],
      "mr-IN": ["अपॉइंटमेंट", "बुक", "वेळ", "शेड्युल"],
    },
  },
  {
    id: "bed_availability",
    keywords: {
      "en-IN": ["bed", "beds", "availability", "ward"],
      "hi-IN": ["बेड", "उपलब्ध", "वार्ड"],
      "mr-IN": ["बेड", "उपलब्ध", "वॉर्ड"],
    },
    respond: {
      "en-IN": "Currently there are 5 beds available in the general ward.",
      "hi-IN": "फिलहाल जनरल वार्ड में 5 बेड उपलब्ध हैं।",
      "mr-IN": "सध्या जनरल वॉर्डमध्ये 5 बेड उपलब्ध आहेत.",
    },
  },
  {
    id: "doctor_available",
    keywords: {
      "en-IN": ["which doctor", "doctor timing", "doctor available"],
      "hi-IN": ["डॉक्टर मौजूद", "डॉक्टर का समय"],
      "mr-IN": ["डॉक्टर उपलब्ध", "डॉक्टरांची वेळ"],
    },
    respond: {
      "en-IN": "Dr. Sharma and Dr. Patil are available today between 10 AM and 4 PM.",
      "hi-IN": "डॉ. शर्मा और डॉ. पाटिल आज सुबह 10 बजे से शाम 4 बजे तक उपलब्ध हैं।",
      "mr-IN": "डॉ. शर्मा आणि डॉ. पाटील आज सकाळी 10 ते संध्याकाळी 4 या वेळेत उपलब्ध आहेत.",
    },
  },
  {
    id: "emergency",
    keywords: {
      "en-IN": ["emergency"],
      "hi-IN": ["इमरजेंसी", "आपातकाल"],
      "mr-IN": ["इमर्जन्सी", "आणीबाणी"],
    },
    respond: {
      "en-IN": "For emergencies, please proceed directly to the emergency ward or dial the hospital emergency line.",
      "hi-IN": "आपातकाल की स्थिति में कृपया सीधे इमरजेंसी वार्ड में जाएं या अस्पताल की इमरजेंसी लाइन पर कॉल करें।",
      "mr-IN": "आणीबाणीच्या परिस्थितीत कृपया थेट इमर्जन्सी वॉर्डमध्ये जा किंवा हॉस्पिटलच्या इमर्जन्सी लाईनवर कॉल करा.",
    },
  },
  {
    id: "ambulance",
    keywords: {
      "en-IN": ["ambulance"],
      "hi-IN": ["एम्बुलेंस"],
      "mr-IN": ["रुग्णवाहिका", "अँब्युलन्स"],
    },
    respond: {
      "en-IN": "I'm dispatching an ambulance request. Please share your current location.",
      "hi-IN": "मैं एम्बुलेंस भेजने का अनुरोध कर रहा हूं। कृपया अपना पता बताएं।",
      "mr-IN": "मी रुग्णवाहिका पाठवण्याची विनंती करत आहे. कृपया तुमचा सध्याचा पत्ता सांगा.",
    },
  },
  {
    id: "medicine",
    keywords: {
      "en-IN": ["medicine", "pharmacy", "tablet"],
      "hi-IN": ["दवा", "फार्मेसी", "गोली"],
      "mr-IN": ["औषध", "फार्मसी", "गोळी"],
    },
    respond: {
      "en-IN": "The pharmacy is located on the ground floor and is open 24 hours.",
      "hi-IN": "फार्मेसी ग्राउंड फ्लोर पर स्थित है और 24 घंटे खुली रहती है।",
      "mr-IN": "फार्मसी ग्राउंड फ्लोअरवर आहे आणि ती 24 तास सुरू असते.",
    },
  },
  {
    id: "visiting_hours",
    keywords: {
      "en-IN": ["visiting hours", "visit", "timing"],
      "hi-IN": ["मिलने का समय", "विज़िट"],
      "mr-IN": ["भेटीची वेळ", "व्हिजिट"],
    },
    respond: {
      "en-IN": "Visiting hours are from 4 PM to 6 PM every day.",
      "hi-IN": "मिलने का समय हर दिन शाम 4 बजे से 6 बजे तक है।",
      "mr-IN": "भेटीची वेळ दररोज संध्याकाळी 4 ते 6 या दरम्यान आहे.",
    },
  },
  {
    id: "lab_report",
    keywords: {
      "en-IN": ["report", "lab", "test result"],
      "hi-IN": ["रिपोर्ट", "लैब", "जांच"],
      "mr-IN": ["रिपोर्ट", "लॅब", "तपासणी"],
    },
    respond: {
      "en-IN": "Your lab reports are usually ready within 24 hours and can be collected from the lab counter.",
      "hi-IN": "आपकी लैब रिपोर्ट आमतौर पर 24 घंटे में तैयार हो जाती है और लैब काउंटर से ली जा सकती है।",
      "mr-IN": "तुमचा लॅब रिपोर्ट सहसा 24 तासांत तयार होतो आणि लॅब काउंटरवरून घेता येतो.",
    },
  },
  {
    id: "discharge",
    keywords: {
      "en-IN": ["discharge"],
      "hi-IN": ["छुट्टी", "डिस्चार्ज"],
      "mr-IN": ["डिस्चार्ज", "सुट्टी"],
    },
    respond: {
      "en-IN": "Discharge process usually takes 2 to 3 hours after doctor approval. Please contact the ward nurse.",
      "hi-IN": "डॉक्टर की मंजूरी के बाद डिस्चार्ज प्रक्रिया में आमतौर पर 2 से 3 घंटे लगते हैं। कृपया वार्ड नर्स से संपर्क करें।",
      "mr-IN": "डॉक्टरांच्या मंजुरीनंतर डिस्चार्ज प्रक्रियेस साधारणतः 2 ते 3 तास लागतात. कृपया वॉर्ड नर्सशी संपर्क साधा.",
    },
  },
  {
    id: "pain",
    keywords: {
      "en-IN": ["pain", "hurt", "ache"],
      "hi-IN": ["दर्द"],
      "mr-IN": ["वेदना", "दुखत"],
    },
    respond: {
      "en-IN": "I'm sorry to hear that. I'll notify the nurse to check on you right away.",
      "hi-IN": "यह सुनकर खेद है। मैं तुरंत नर्स को सूचित करता हूं ताकि वह आपकी जांच कर सके।",
      "mr-IN": "हे ऐकून वाईट वाटले. मी लगेच नर्सला कळवतो जेणेकरून ती तुम्हाला तपासेल.",
    },
  },
  {
    id: "thanks",
    keywords: {
      "en-IN": ["thank you", "thanks"],
      "hi-IN": ["धन्यवाद", "शुक्रिया"],
      "mr-IN": ["धन्यवाद", "आभारी"],
    },
    respond: {
      "en-IN": "You're welcome! Let me know if you need anything else.",
      "hi-IN": "आपका स्वागत है! अगर आपको कुछ और चाहिए तो बताइए।",
      "mr-IN": "स्वागत आहे! तुम्हाला आणखी काही हवे असल्यास सांगा.",
    },
  },
];

// Scores every intent against the transcript and returns the best match
// above the confidence threshold, or null if nothing scores high enough.
export function classifyIntent(text, language) {
  const lowerText = text.toLowerCase();
  let best = null;

  for (const intent of INTENTS) {
    const langKeywords = intent.keywords[language] || intent.keywords["en-IN"];
    const matched = langKeywords.filter((kw) =>
      lowerText.includes(kw.toLowerCase())
    );
    const score = matched.length / langKeywords.length;

    if (score > 0 && (!best || score > best.score)) {
      best = { intent, score, matchedKeywords: matched };
    }
  }

  if (!best || best.score < MIN_CONFIDENCE) return null;
  return best;
}