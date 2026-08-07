export default function SettingsPanel({ settings, onChange }) {
  return (
    <div className="settings-panel">
      <div className="setting-row">
        <label>Minimum Confidence Threshold</label>
        <input
          type="range"
          min="0"
          max="1"
          step="0.05"
          value={settings.confidenceThreshold}
          onChange={(e) =>
            onChange({ ...settings, confidenceThreshold: parseFloat(e.target.value) })
          }
        />
        <span className="setting-value">
          {Math.round(settings.confidenceThreshold * 100)}%
        </span>
      </div>

      <div className="setting-row">
        <label>Auto-restart listening after reply</label>
        <input
          type="checkbox"
          checked={settings.autoRestart}
          onChange={(e) => onChange({ ...settings, autoRestart: e.target.checked })}
        />
      </div>

      <div className="setting-row">
        <label>Speech rate</label>
        <input
          type="range"
          min="0.5"
          max="1.5"
          step="0.1"
          value={settings.speechRate}
          onChange={(e) =>
            onChange({ ...settings, speechRate: parseFloat(e.target.value) })
          }
        />
        <span className="setting-value">{settings.speechRate}x</span>
      </div>
    </div>
  );
}