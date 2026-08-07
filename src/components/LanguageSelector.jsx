import { LANGUAGES } from "../config/languages";

export default function LanguageSelector({ language, onChange, disabled }) {
  return (
    <div className="language-selector">
      <label htmlFor="lang-select">Language</label>
      <select
        id="lang-select"
        value={language}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
      >
        {LANGUAGES.map((lang) => (
          <option key={lang.code} value={lang.code}>
            {lang.label}
          </option>
        ))}
      </select>
    </div>
  );
}