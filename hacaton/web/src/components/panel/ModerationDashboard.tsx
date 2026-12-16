import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, CATEGORY_LABELS, clearToken } from "../../api";
import { formatNumber as number } from "../../format";
import s from "./dashboard.module.css";
import { type Bucket, TrafficChart } from "./TrafficChart";

type Counts = Record<string, number>;
interface Chat {
  id: number;
  title: string;
}
interface Dashboard {
  series: Bucket[];
  categories: Counts;
  actions: Counts;
  cascade: {
    l0: number;
    l1: number;
    cache: number;
    l2: number;
    tokens_saved: number;
    usd_saved: number;
  };
  chats: (Chat & {
    messages: number;
    violations: number;
    block_rate: number;
    appeal_rate: number;
    fp_rate: number;
  })[];
  appeals: {
    open: number;
    overdue: number;
    resolved: number;
    rejected: number;
    within_sla: number;
  };
}

const periods = { "24h": "24 ч", "7d": "7 дней", "14d": "14 дней", "30d": "30 дней" };
const categories = {
  ...CATEGORY_LABELS,
  SPAM: "Спам",
  SIMHASH: "SimHash · похожие сообщения",
  RAID: "Рейд",
};
const actions = {
  ALLOW: "Пропуск",
  DELETE: "Удаление",
  WARN: "Предупреждение",
  MUTE: "Ограничение сообщений",
  BAN: "Блокировка",
  KICK: "Исключение",
  REVIEW: "Проверка",
  QUEUED_REVIEW: "В очереди на проверку",
  DRY_RUN: "Теневой режим",
  SUPPRESSED: "Подавлено",
  BLOCK: "Блокировка",
};
const stages = [
  ["l0", "L0 · Фильтры", "var(--color-sage)"],
  ["l1", "L1 · Правила", "var(--color-warn)"],
  ["cache", "Кэш", "var(--color-sand)"],
  ["l2", "L2 · LLM", "var(--color-clay)"],
] as const;

function share(value: number, total: number) {
  return total ? `${number(Math.round((1000 * value) / total) / 10)}%` : "—";
}

function Bars({ counts, labels }: { counts: Counts; labels: Record<string, string> }) {
  const rows = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  const max = rows[0]?.[1];
  if (!max) return <p className="muted">За этот период данных нет.</p>;
  return rows.map(([key, value]) => (
    <div key={key} data-key={key}>
      <div className={s.row}>
        <span>{labels[key.toUpperCase()] ?? key}</span>
        <b>{number(value)}</b>
      </div>
      <div className={s.track}>
        <span style={{ width: `${(100 * value) / max}%` }} />
      </div>
    </div>
  ));
}

function Cascade({ data }: { data: Dashboard["cascade"] }) {
  const total = stages.reduce((sum, [key]) => sum + data[key], 0);
  return (
    <section className="panel-section" data-testid="dashboard-cascade">
      <h3>Каскад проверок</h3>
      <strong className={s.figure}>{share(total - data.l2, total)}</strong> без вызова LLM
      <div className={s.stack} aria-hidden="true">
        {stages.map(([key, , color]) => (
          <span key={key} style={{ flex: data[key], background: color }} />
        ))}
      </div>
      {stages.map(([key, label, color]) => (
        <div key={key} className={s.row}>
          <span>
            <i className={s.dot} style={{ background: color }} />
            {label}
          </span>
          <span>
            {number(data[key])} · <b>{share(data[key], total)}</b>
          </span>
        </div>
      ))}
      <div className={s.note}>
        Экономия (оценка): <b>{number(data.tokens_saved)}</b> токенов ·{" "}
        <b>
          {data.usd_saved.toLocaleString("ru-RU", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 6,
          })}{" "}
          USD
        </b>
      </div>
    </section>
  );
}

function Appeals({ data }: { data: Dashboard["appeals"] }) {
  const closed = data.resolved + data.rejected;
  return (
    <section className="panel-section" data-testid="dashboard-appeals">
      <h3>Апелляции и SLA</h3>
      <strong className={s.figure}>{share(data.within_sla, closed)}</strong> закрыто в срок
      <div className={s.note}>
        {closed
          ? `${number(data.within_sla)} из ${number(closed)} закрытых`
          : "Закрытых апелляций нет"}
      </div>
      <div className={s.row}>
        Открыто <b>{number(data.open)}</b>
      </div>
      <div className={s.row}>
        Из них просрочено{" "}
        <b className={data.overdue ? s.violations : undefined}>{number(data.overdue)}</b>
      </div>
      <div className={s.row}>
        Удовлетворено <b>{number(data.resolved)}</b>
      </div>
      <div className={s.row}>
        Отклонено <b>{number(data.rejected)}</b>
      </div>
      <Link to="/app/incidents">Перейти к инцидентам</Link>
    </section>
  );
}

function Health({ chats }: { chats: Dashboard["chats"] }) {
  const ranked = [...chats].sort(
    (a, b) => b.violations - a.violations || b.block_rate - a.block_rate,
  );
  return (
    <section className={`panel-section ${s.wide}`} data-testid="dashboard-health">
      <h3>Состояние чатов · по числу нарушений</h3>
      {!ranked.length ? (
        <p className="muted">Нет чатов для сравнения.</p>
      ) : (
        <ol className={s.ranking}>
          {ranked.map((chat, i) => (
            <li key={chat.id}>
              <strong>
                {i + 1}. {chat.title || `Чат #${chat.id}`}
              </strong>
              <span>
                Сообщения <b>{number(chat.messages)}</b>
              </span>
              <span>
                Нарушения <b>{number(chat.violations)}</b>
              </span>
              <span>
                Блокировки <b>{number(chat.block_rate)}%</b>
              </span>
              <span>
                Апелляции <b>{number(chat.appeal_rate)}%</b>
              </span>
              <span>
                Ложные срабатывания <b>{number(chat.fp_rate)}%</b>
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

export function ModerationDashboard() {
  const navigate = useNavigate();
  const [period, setPeriod] = useState("14d");
  const [chat, setChat] = useState("");
  const [options, setOptions] = useState<Chat[]>([]);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Dashboard | "error" | null>(null);

  useEffect(() => {
    let active = true;
    api<{ items: Chat[] }>("/api/panel/chats")
      .then(({ items }) => {
        if (active) setOptions(items);
      })
      .catch(() => {
        /* The dashboard ranking also supplies filter options. */
      });
    return () => {
      active = false;
    };
  }, []);

  const query = new URLSearchParams({ window: period });
  if (chat) query.set("chat_id", chat);
  const url = `/api/panel/analytics/dashboard?${query}`;
  // biome-ignore lint/correctness/useExhaustiveDependencies: attempt retries the same URL
  useEffect(() => {
    let active = true;
    setResult(null);
    api<Dashboard>(url)
      .then((data) => {
        if (!active) return;
        setResult(data);
        if (!chat) setOptions((previous) => (previous.length ? previous : data.chats));
      })
      .catch((error) => {
        if (!active) return;
        if (error instanceof ApiError && error.status === 401) {
          clearToken();
          navigate("/login", { replace: true });
        } else setResult("error");
      });
    return () => {
      active = false;
    };
  }, [url, chat, navigate, attempt]);

  return (
    <section className={s.dashboard} data-testid="dashboard" aria-label="Аналитика модерации">
      <div className={`panel-section ${s.wide}`}>
        <div className={s.controls}>
          <h2>Динамика модерации</h2>
          <select
            data-testid="dashboard-chat"
            aria-label="Чат для аналитики"
            value={chat}
            onChange={(event) => setChat(event.target.value)}
          >
            <option value="">Все чаты</option>
            {options.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title || `Чат #${item.id}`}
              </option>
            ))}
          </select>
          <div className={s.periods}>
            {Object.entries(periods).map(([key, label]) => (
              <button
                type="button"
                key={key}
                data-testid={`dashboard-window-${key}`}
                aria-pressed={period === key}
                onClick={() => setPeriod(key)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        {!result ? (
          <div role="status" className={s.state} data-testid="dashboard-loading">
            <span className="spinner" /> Загружаем аналитику…
          </div>
        ) : result === "error" ? (
          <div className="banner banner-danger" role="alert" data-testid="dashboard-error">
            Не удалось загрузить аналитику.{" "}
            <button
              className="btn btn-ghost btn-small"
              type="button"
              onClick={() => setAttempt((n) => n + 1)}
            >
              Повторить
            </button>
          </div>
        ) : (
          <TrafficChart key={url} series={result.series} hourly={period === "24h"} />
        )}
      </div>
      {result && result !== "error" && (
        <>
          <section className="panel-section" data-testid="dashboard-categories">
            <h3>Категории и сигналы</h3>
            <Bars counts={result.categories} labels={categories} />
            <div className={s.note}>Сигналы SimHash и рейда могут пересекаться с категориями.</div>
          </section>
          <Cascade data={result.cascade} />
          <Health chats={result.chats} />
          <section className={`panel-section ${s.actions}`} data-testid="dashboard-actions">
            <h3>Действия модерации</h3>
            <Bars counts={result.actions} labels={actions} />
          </section>
          <Appeals data={result.appeals} />
        </>
      )}
    </section>
  );
}
