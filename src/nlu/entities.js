// Extracts structured data (doctor name, date, time) from raw transcript text.
// Rule-based pattern matching today; this is the same slot where a real
// NER (Named Entity Recognition) model would plug in later.

const DATE_WORDS = {
  "en-IN": { today: "today", tomorrow: "tomorrow", "day after tomorrow": "day after tomorrow" },
  "hi-IN": { "आज": "आज", "कल": "कल", "परसों": "परसों" },
  "mr-IN": { "आज": "आज", "उद्या": "उद्या", "परवा": "परवा" },
};

const TIME_WORDS = {
  "en-IN": { morning: "morning", afternoon: "afternoon", evening: "evening", night: "night", noon: "noon" },
  "hi-IN": { "सुबह": "सुबह", "दोपहर": "दोपहर", "शाम": "शाम", "रात": "रात" },
  "mr-IN": { "सकाळी": "सकाळी", "दुपारी": "दुपारी", "संध्याकाळी": "संध्याकाळी", "रात्री": "रात्री" },
};

const CLOCK_TIME_REGEX = /(\d{1,2}(:\d{2})?\s?(am|pm))/i;

const DOCTOR_PATTERNS = {
  "en-IN": /dr\.?\s+([a-z]+)/i,
  "hi-IN": /डॉ\.?\s*([\u0900-\u097F]+)/,
  "mr-IN": /डॉ\.?\s*([\u0900-\u097F]+)/,
};

export function extractDate(text, language) {
  const words = DATE_WORDS[language] || DATE_WORDS["en-IN"];
  const lowerText = text.toLowerCase();
  for (const key of Object.keys(words)) {
    if (lowerText.includes(key.toLowerCase()) || text.includes(key)) return words[key];
  }
  return null;
}

export function extractTime(text, language) {
  const clockMatch = text.match(CLOCK_TIME_REGEX);
  if (clockMatch) return clockMatch[0];

  const words = TIME_WORDS[language] || TIME_WORDS["en-IN"];
  const lowerText = text.toLowerCase();
  for (const key of Object.keys(words)) {
    if (lowerText.includes(key.toLowerCase()) || text.includes(key)) return words[key];
  }
  return null;
}

export function extractDoctorName(text, language) {
  const pattern = DOCTOR_PATTERNS[language] || DOCTOR_PATTERNS["en-IN"];
  const match = text.match(pattern);
  if (match) return match[1];
  return null;
}

export function extractEntities(text, language) {
  return {
    doctor: extractDoctorName(text, language),
    date: extractDate(text, language),
    time: extractTime(text, language),
  };
}