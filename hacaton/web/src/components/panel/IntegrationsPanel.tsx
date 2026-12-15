import { useCallback, useEffect, useState } from "react";
import {
  type CapabilityData,
  fetchCapabilities,
  fetchIdentities,
  linkIdentity,
  type PlatformIdentityItem,
  unlinkIdentity,
} from "../../api";

export function IntegrationsPanel() {
  const [capabilities, setCapabilities] = useState<CapabilityData | null>(null);
  const [identities, setIdentities] = useState<PlatformIdentityItem[]>([]);
  const [platform, setPlatform] = useState("telegram");
  const [accountId, setAccountId] = useState("");
  const [identityKey, setIdentityKey] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [caps, links] = await Promise.all([fetchCapabilities(), fetchIdentities()]);
      setCapabilities(caps);
      setIdentities(links);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить интеграции");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function onLink() {
    if (!accountId.trim()) return;
    try {
      await linkIdentity({
        platform,
        platform_user_id: accountId.trim(),
        identity_key: identityKey.trim() || undefined,
      });
      setAccountId("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось связать аккаунт");
    }
  }

  async function onUnlink(id: number) {
    try {
      await unlinkIdentity(id);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить связь");
    }
  }

  return (
    <section className="panel-section" aria-labelledby="capabilities-title">
      <h2 id="capabilities-title">Возможности платформ и связи аккаунтов</h2>
      {error && <div className="error-text">{error}</div>}
      {capabilities && (
        <div style={{ overflowX: "auto" }}>
          <table className="exec-table">
            <thead>
              <tr>
                <th>Возможность</th>
                {capabilities.platforms.map((item) => (
                  <th key={item.platform}>
                    {item.title} {item.configured ? "" : "(не настроено)"}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {capabilities.badge_table.map((row) => (
                <tr key={row.feature}>
                  <td>{row.title}</td>
                  {capabilities.platforms.map((item) => (
                    <td key={item.platform}>
                      <span className="badge">{row.badges[item.platform] ?? "no"}</span>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h3>Кросс-платформенные связи (org-scoped)</h3>
      <div className="inline-actions">
        <select
          aria-label="Платформа"
          value={platform}
          onChange={(event) => setPlatform(event.target.value)}
        >
          <option value="telegram">telegram</option>
          <option value="vk">vk</option>
          <option value="max">max</option>
        </select>
        <input
          aria-label="ID аккаунта на платформе"
          value={accountId}
          onChange={(event) => setAccountId(event.target.value)}
          placeholder="platform_user_id"
        />
        <input
          aria-label="Ключ связанной личности"
          value={identityKey}
          onChange={(event) => setIdentityKey(event.target.value)}
          placeholder="identity_key (общий для связи)"
        />
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void onLink()}>
          Связать
        </button>
      </div>
      <ul style={{ listStyle: "none", padding: 0 }}>
        {identities.map((item) => (
          <li key={item.id} style={{ marginBottom: 6 }}>
            <span className="badge">{item.identity_key}</span> {item.platform}:
            {item.platform_user_id}
            <button
              type="button"
              className="btn btn-quiet btn-small"
              style={{ marginLeft: 8 }}
              onClick={() => void onUnlink(item.id)}
            >
              Удалить
            </button>
          </li>
        ))}
      </ul>
      <p className="muted" style={{ fontSize: 13 }}>
        SIEM-экспорт аудита:{" "}
        <a href="/api/panel/audit/export?format=json" target="_blank" rel="noreferrer">
          JSON
        </a>{" "}
        ·{" "}
        <a href="/api/panel/audit/export?format=cef" target="_blank" rel="noreferrer">
          CEF
        </a>
      </p>
    </section>
  );
}
