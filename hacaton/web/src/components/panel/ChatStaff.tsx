import { useEffect, useState } from "react";
import { api } from "../../api";

const ranks = ["helper", "moderator", "senior", "admin", "director"] as const;
type Rank = (typeof ranks)[number];
const labels = {
  helper: "Помощник",
  moderator: "Модератор",
  senior: "Старший модератор",
  admin: "Администратор",
  director: "Директор",
};
const commands = {
  helper: "/warn · /diag · /staff",
  moderator: "+ /mute · /unmute · /del",
  senior: "+ /ban · /unban · /kick · /dryrun",
  admin: "Панель: правила и ранги 1–3",
  director: "Панель: вся организация, команда и ключи ИИ",
};
const colors = {
  helper: "badge-sage",
  moderator: "badge-clay",
  senior: "badge-warn",
  admin: "badge-warn",
  director: "badge-danger",
};
interface Member {
  user_id: string;
  rank: Rank;
  panel_access: boolean;
}

interface Props {
  chatId: number;
  ceiling: number;
  canGrant: boolean;
  self: string;
  onError: (error: unknown, fallback: string) => string;
  notify: (message: string) => void;
  setSaving: (saving: boolean) => void;
}

function Badge({ rank }: { rank: Rank }) {
  return (
    <span className={`badge ${colors[rank]}`} data-rank={rank}>
      {labels[rank]}
    </span>
  );
}

function RankOptions({ ceiling }: { ceiling: number }) {
  return ranks.slice(0, ceiling - 1).map((rank, index) => (
    <option key={rank} value={rank}>
      {index + 1} · {labels[rank]} · {rank}
    </option>
  ));
}

export function ChatStaff({ chatId, onError, notify, setSaving, ceiling, self, canGrant }: Props) {
  const path = `/api/panel/chats/${chatId}/staff`;
  const [members, setMembers] = useState<Member[] | null>(null);
  const [error, setError] = useState("");
  const [userId, setUserId] = useState("");
  const [rank, setRank] = useState<Rank>("helper");
  const [drafts, setDrafts] = useState<Record<string, Rank>>({});
  const [confirm, setConfirm] = useState("");
  const [pending, setPending] = useState("");
  const id = userId.trim();
  const invalid =
    !/^[1-9][0-9]{0,19}$/.test(id) || id === self || (canGrant && BigInt(id) >= 2n ** 63n);
  const duplicate = members?.some((member) => member.user_id === id);
  const lower = (value: Rank) => ranks.includes(value) && ranks.indexOf(value) + 1 < ceiling;

  useEffect(() => {
    if (members || error) return;
    let active = true;
    async function load() {
      try {
        const data = await api<{ items: Member[] }>(path);
        if (active) setMembers(data.items);
      } catch (err) {
        if (active) setError(onError(err, "Не удалось загрузить список модераторов."));
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [path, members, error, onError]);

  async function change(target: string, next: Rank | null, adding = false) {
    if (!members || pending || (adding && (invalid || duplicate))) return;
    if (
      target === self ||
      (next && !lower(next)) ||
      (!adding && !members.some((m) => m.user_id === target && lower(m.rank)))
    )
      return;
    setPending(target);
    setSaving(true);
    setError("");
    try {
      const result = await api<{ ok: boolean }>(
        `${path}/${encodeURIComponent(target)}`,
        next ? { method: "PUT", body: JSON.stringify({ rank: next }) } : { method: "DELETE" },
      );
      if (!result.ok) throw new Error("Сервер не подтвердил изменение ранга.");
      if (adding && next) {
        setMembers([{ user_id: target, rank: next, panel_access: false }, ...members]);
        setUserId("");
        setRank("helper");
      } else {
        setMembers(
          next
            ? members.map((member) =>
                member.user_id === target ? { ...member, rank: next, panel_access: false } : member,
              )
            : members.filter((member) => member.user_id !== target),
        );
      }
      setDrafts((prev) => {
        const copy = { ...prev };
        delete copy[target];
        return copy;
      });
      setConfirm("");
      notify(next ? `ID ${target} · ${labels[next]}` : `Ранг снят · ID ${target}`);
    } catch (err) {
      setError(onError(err, "Не удалось изменить ранг. Повторите попытку."));
    } finally {
      setPending("");
      setSaving(false);
    }
  }

  async function grant(uid: string, enabled: boolean, current: Rank) {
    if (!members || pending || !canGrant || uid === self) return;
    if (
      !window.confirm(
        `${enabled ? "Выдать" : "Отозвать"} доступ к панели для Telegram ID ${uid}? ${enabled && current === "director" ? "Ранг 5 получит полный доступ ко всей организации и ключам ИИ." : labels[current]}`,
      )
    )
      return;
    setPending(uid);
    setSaving(true);
    setError("");
    try {
      const result = await api<{ ok: boolean }>(`${path}/${encodeURIComponent(uid)}/panel-access`, {
        method: "PUT",
        body: JSON.stringify(enabled ? { enabled, expected_rank: current } : { enabled }),
      });
      if (!result.ok) throw new Error("Доступ не изменён.");
      setMembers(
        members.map((member) =>
          member.user_id === uid ? { ...member, panel_access: enabled } : member,
        ),
      );
      notify(enabled ? "Доступ к панели выдан" : "Доступ к панели отозван");
    } catch (err) {
      setError(onError(err, "Не удалось изменить доступ к панели."));
    } finally {
      setPending("");
      setSaving(false);
    }
  }

  return (
    <section className="chat-controls" aria-labelledby="staff-title">
      <h3 id="staff-title">Команда чата {members && `· ${members.length}`}</h3>
      <p className="muted">
        Ранг в чате сам по себе не открывает панель. Владелец выдаёт доступ отдельно по привязанному
        Telegram ID. Изменение ранга отзывает доступ в этом чате. Ранги 1–2 видят инциденты и
        разбирают апелляции, 3–4 также меняют правила и управляют младшими рангами.
      </p>
      {ranks.map((value) => (
        <div key={value} className="chat-rank-guide">
          <Badge rank={value} />
          <span>{commands[value]}</span>
        </div>
      ))}
      {!members &&
        (error ? (
          <button
            className="btn btn-ghost btn-small"
            type="button"
            onClick={() => {
              setError("");
            }}
          >
            Повторить загрузку
          </button>
        ) : (
          <p role="status">Загружаем команду…</p>
        ))}
      {members && (
        <fieldset className="chat-staff-fields" disabled={!!pending}>
          <legend>Назначить ранг</legend>
          <form
            className="chat-control-line"
            onSubmit={(event) => {
              event.preventDefault();
              void change(id, rank, true);
            }}
          >
            <label htmlFor="staff-user-id">
              ID пользователя
              <input
                id="staff-user-id"
                type="text"
                inputMode="numeric"
                placeholder="Например, 123456"
                value={userId}
                onChange={(event) => setUserId(event.target.value)}
                aria-invalid={Boolean(userId && (invalid || duplicate))}
                aria-describedby="staff-id-help"
                required
              />
            </label>
            <label htmlFor="staff-rank">
              Ранг
              <select
                id="staff-rank"
                value={rank}
                onChange={(event) => setRank(event.target.value as Rank)}
              >
                <RankOptions ceiling={ceiling} />
              </select>
            </label>
            <button
              id="staff-add"
              className="btn btn-primary btn-small"
              type="submit"
              disabled={invalid || duplicate}
            >
              Назначить
            </button>
          </form>
          <p
            className={userId && (invalid || duplicate) ? "error-text" : "muted"}
            id="staff-id-help"
            aria-live="polite"
          >
            {id === self && id
              ? "Нельзя изменить собственный ранг."
              : duplicate
                ? "Ранг уже назначен. Измените его в списке ниже."
                : canGrant
                  ? "Укажите положительный числовой Telegram ID без нуля в начале."
                  : "ID на платформе чата: от 1 до 20 цифр, без нуля в начале."}
          </p>
          {members.length === 0 && (
            <p className="muted">
              Пока никто не назначен. Добавьте первого участника команды по ID.
            </p>
          )}
          {members.map(({ user_id: uid, rank: current, panel_access }) => (
            <div className="chat-control-line chat-staff-row" key={uid} data-staff-id={uid}>
              <div>
                <strong>ID {uid}</strong>
                <Badge rank={current} />
              </div>
              {uid !== self &&
                lower(current) &&
                (confirm === uid ? (
                  <>
                    <span>Снять ранг?</span>
                    <button
                      type="button"
                      className="btn btn-ghost btn-small"
                      onClick={() => setConfirm("")}
                    >
                      Отмена
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary btn-small"
                      data-action="confirm"
                      aria-label={`Подтвердить снятие ранга ${uid}`}
                      onClick={() => void change(uid, null)}
                    >
                      Подтвердить
                    </button>
                  </>
                ) : (
                  <>
                    <select
                      aria-label={`Ранг пользователя ${uid}`}
                      value={drafts[uid] ?? current}
                      onChange={(event) =>
                        setDrafts({ ...drafts, [uid]: event.target.value as Rank })
                      }
                    >
                      <RankOptions ceiling={ceiling} />
                    </select>
                    <button
                      type="button"
                      className="btn btn-sage btn-small"
                      data-action="save"
                      aria-label={`Сохранить ранг ${uid}`}
                      disabled={!drafts[uid] || drafts[uid] === current}
                      onClick={() => void change(uid, drafts[uid])}
                    >
                      Сохранить
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-small"
                      data-action="remove"
                      aria-label={`Снять ранг ${uid}`}
                      onClick={() => setConfirm(uid)}
                    >
                      Снять
                    </button>
                    {canGrant && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-small"
                        data-action="panel-access"
                        disabled={!!drafts[uid] && drafts[uid] !== current}
                        onClick={() => void grant(uid, !panel_access, current)}
                      >
                        {panel_access ? "Отозвать доступ к панели" : "Выдать доступ к панели"}
                      </button>
                    )}
                  </>
                ))}
            </div>
          ))}
        </fieldset>
      )}
      {pending && <p role="status">Сохраняем изменения для ID {pending}…</p>}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
