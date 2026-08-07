export default function AnalyticsPanel({ history }) {
  if (history.length === 0) {
    return (
      <div className="analytics-panel empty">
        <p>No session data yet. Start a conversation to see analytics.</p>
      </div>
    );
  }

  const totalTurns = history.length;
  const avgConfidence =
    history.reduce((sum, t) => sum + (t.confidence || 0), 0) / totalTurns;

  const intentCounts = history.reduce((acc, t) => {
    acc[t.intentId] = (acc[t.intentId] || 0) + 1;
    return acc;
  }, {});

  const languageCounts = history.reduce((acc, t) => {
    acc[t.language] = (acc[t.language] || 0) + 1;
    return acc;
  }, {});

  const sortedIntents = Object.entries(intentCounts).sort((a, b) => b[1] - a[1]);
  const maxIntentCount = Math.max(...Object.values(intentCounts));

  return (
    <div className="analytics-panel">
      <div className="analytics-cards">
        <div className="stat-card">
          <div className="stat-value">{totalTurns}</div>
          <div className="stat-label">Total Turns</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{Math.round(avgConfidence * 100)}%</div>
          <div className="stat-label">Avg. Confidence</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{Object.keys(intentCounts).length}</div>
          <div className="stat-label">Unique Intents</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{Object.keys(languageCounts).length}</div>
          <div className="stat-label">Languages Used</div>
        </div>
      </div>

      <h4>Intent Distribution</h4>
      <div className="intent-bars">
        {sortedIntents.map(([intent, count]) => (
          <div key={intent} className="intent-bar-row">
            <span className="intent-bar-label">{intent}</span>
            <div className="intent-bar-track">
              <div
                className="intent-bar-fill"
                style={{ width: `${(count / maxIntentCount) * 100}%` }}
              />
            </div>
            <span className="intent-bar-count">{count}</span>
          </div>
        ))}
      </div>

      <h4>Language Usage</h4>
      <div className="language-usage">
        {Object.entries(languageCounts).map(([lang, count]) => (
          <span key={lang} className="lang-pill">
            {lang}: {count}
          </span>
        ))}
      </div>
    </div>
  );
}