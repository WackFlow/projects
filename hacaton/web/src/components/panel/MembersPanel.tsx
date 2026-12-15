import { useCallback, useEffect, useState } from "react";
import {
  createInvitation,
  fetchInvitations,
  fetchMembers,
  type InvitationItem,
  type MemberItem,
  revokeInvitation,
  updateMemberRole,
} from "../../api";

const ROLES = ["owner", "admin", "viewer"];

export function MembersPanel() {
  const [members, setMembers] = useState<MemberItem[]>([]);
  const [invitations, setInvitations] = useState<InvitationItem[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("viewer");
  const [createdUrl, setCreatedUrl] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [memberList, inviteList] = await Promise.all([fetchMembers(), fetchInvitations()]);
      setMembers(memberList);
      setInvitations(inviteList);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить участников");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function onCreate() {
    try {
      const created = await createInvitation(email.trim(), role);
      setCreatedUrl(created.accept_url ?? created.token_prefix);
      setEmail("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось создать приглашение");
    }
  }

  async function onRoleChange(userId: number, nextRole: string) {
    try {
      await updateMemberRole(userId, nextRole);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить роль");
    }
  }

  async function onRevoke(id: number) {
    try {
      await revokeInvitation(id);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось отозвать приглашение");
    }
  }

  return (
    <section className="panel-section" aria-labelledby="members-title">
      <h2 id="members-title">Участники и приглашения</h2>
      {error && <div className="error-text">{error}</div>}
      <ul style={{ listStyle: "none", padding: 0 }}>
        {members.map((member) => (
          <li key={member.user_id} style={{ marginBottom: 8 }}>
            <strong>{member.name || member.email || `#${member.user_id}`}</strong>{" "}
            {member.email && <span className="muted">({member.email})</span>}
            <select
              aria-label={`Роль пользователя ${member.email || member.user_id}`}
              value={member.role}
              onChange={(event) => void onRoleChange(member.user_id, event.target.value)}
              style={{ marginLeft: 8 }}
            >
              {ROLES.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </li>
        ))}
      </ul>
      <div className="inline-actions">
        <input
          type="email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          placeholder="email (необязательно)"
          aria-label="Email приглашаемого"
        />
        <select
          value={role}
          onChange={(event) => setRole(event.target.value)}
          aria-label="Роль приглашаемого"
        >
          {ROLES.map((item) => (
            <option key={item} value={item}>
              {item}
            </option>
          ))}
        </select>
        <button type="button" className="btn btn-primary btn-small" onClick={() => void onCreate()}>
          Пригласить
        </button>
      </div>
      {createdUrl && (
        <p className="mono" role="status" style={{ wordBreak: "break-all" }}>
          Ссылка приглашения: {createdUrl}
        </p>
      )}
      {invitations.length > 0 && (
        <ul style={{ listStyle: "none", padding: 0, marginTop: 12 }}>
          {invitations.map((item) => (
            <li key={item.id} style={{ marginBottom: 6 }}>
              #{item.id} · {item.role} · {item.email || "любой email"} ·{" "}
              {item.active ? "активно" : "неактивно"}
              {item.active && (
                <button
                  type="button"
                  className="btn btn-quiet btn-small"
                  style={{ marginLeft: 8 }}
                  onClick={() => void onRevoke(item.id)}
                >
                  Отозвать
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
