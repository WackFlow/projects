import { useEffect, useState } from "react";
import { api } from "../../api";

const ranks = ["helper", "moderator", "senior"] as const;
type Rank = (typeof ranks)[number];
const labels = { helper: "Помощник", moderator: "Модератор", senior: "Старший модератор" };
const commands = {
  helper: "/warn · /diag · /staff",
  moderator: "+ /mute · /unmute · /del",
  senior: "+ /ban · /unban · /kick · /dryrun",
};
const colors = { helper: "badge-sage", moderator: "badge-clay", senior: "badge-warn" };
interface Member {
  user_id: string;
  rank: Rank;
}

interface Props {
  chatId: number;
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

function RankOptions() {
  return ranks.map((rank) => (
    <option key={rank} value={rank}>
      {labels[rank]} · {rank}
    </option>
  ));
}

export function ChatStaff({ chatId, onError, notify, setSaving }: Props) {
  const path = `/api/panel/chats/${chatId}/staff`;
  const [members, setMembers] = useState<Member[] | null>(null);
  const [error, setError] = useState("");
  const [userId, setUserId] = useState("");
  const [rank, setRank] = useState<Rank>("helper");
  const [drafts, setDrafts] = useState<Record<string, Rank>>({});
  const [confirm, setConfirm] = useState("");
  const [pending, setPending] = useState("");
  const id = userId.trim();
  const invalid = !/^[1-9][0-9]{0,19}$/.test(id);
  const duplicate = members?.some((member) => member.user_id === id);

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
        setMembers([{ user_id: target, rank: next }, ...members]);
        setUserId("");
        setRank("helper");
      } else {
        setMembers(
          next
            ? members.map((member) =>
                member.user_id === target ? { ...member, rank: next } : member,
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

  return (
    <section className="chat-controls" aria-labelledby="staff-title">
      <h3 id="staff-title">Команда чата {members && `· ${members.length}`}</h3>
      <p className="muted">
        Ранг даёт доступ к командам бота только в этом чате. Каждый следующий ранг включает права
        предыдущего.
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
                <RankOptions />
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
            {duplicate
              ? "Ранг уже назначен. Измените его в списке ниже."
              : "ID на платформе чата: от 1 до 20 цифр, без нуля в начале."}
          </p>
          {members.length === 0 && (
            <p className="muted">
              Пока никто не назначен. Добавьте первого участника команды по ID.
            </p>
          )}
          {members.map(({ user_id: uid, rank: current }) => (
            <div className="chat-control-line chat-staff-row" key={uid} data-staff-id={uid}>
              <div>
                <strong>ID {uid}</strong>
                <Badge rank={current} />
              </div>
              {confirm === uid ? (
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
                    <RankOptions />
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
                </>
              )}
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
