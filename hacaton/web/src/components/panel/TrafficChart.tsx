import { useId, useState } from "react";
import { formatNumber } from "../../format";
import s from "./dashboard.module.css";

export interface Bucket {
  bucket: string;
  messages: number;
  violations: number;
}

const metrics = ["messages", "violations"] as const;
const labels = { messages: "Сообщения", violations: "Нарушения" };

export function TrafficChart({ series, hourly }: { series: Bucket[]; hourly: boolean }) {
  const id = useId();
  const last = series.length - 1;
  const [index, setIndex] = useState(last);
  const [visible, setVisible] = useState(false);
  if (!series.some((row) => row.messages || row.violations)) {
    return (
      <p className="muted" data-testid="dashboard-empty">
        За этот период нет сообщений и нарушений. Выберите другой период или чат.
      </p>
    );
  }

  const x = (i: number) => (last ? (100 * i) / last : 50);
  const lines = metrics.map((key) => {
    const values = series.map((row) => row[key]);
    const peak = Math.max(...values);
    const y = (value: number) => 100 - (100 * value) / (peak || 1);
    const path = values.map((value, i) => `${i ? "L" : "M"}${x(i)},${y(value)}`).join(" ");
    return { key, peak, path, total: values.reduce((a, b) => a + b, 0), top: y(values[index]) };
  });
  const date = (i: number, full = false) => {
    const raw = series[i].bucket;
    const day = `${raw.slice(8, 10)}.${raw.slice(5, 7)}`;
    return hourly ? `${full ? `${day} ` : ""}${raw.slice(11, 16)}` : day;
  };
  const summary = `${date(index, true)} UTC · Сообщения: ${formatNumber(series[index].messages)} · Нарушения: ${formatNumber(series[index].violations)}`;
  const ticks = new Set([0, Math.round(last / 3), Math.round((last * 2) / 3), last]);
  return (
    <div>
      <div className={s.legend}>
        {lines.map(({ key, total, peak }) => (
          <div key={key} className={s[key]}>
            <span>{labels[key]}</span> <strong>{formatNumber(total)}</strong>
            <small>Шкала: 0–{formatNumber(peak)}</small>
          </div>
        ))}
      </div>
      <div className={s.plot}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          {lines.map(({ key, path }) => (
            <g key={key} className={s[key]}>
              <defs>
                <linearGradient id={`${id}-${key}`} x2="0" y2="1">
                  <stop stopColor="currentColor" stopOpacity="0.22" />
                  <stop offset="1" stopColor="currentColor" stopOpacity="0.01" />
                </linearGradient>
              </defs>
              <path d={`${path} L100,100 L0,100 Z`} fill={`url(#${id}-${key})`} />
              <path
                d={path}
                fill="none"
                stroke="currentColor"
                strokeWidth="2.5"
                strokeDasharray={key === "violations" ? "6 4" : undefined}
                vectorEffect="non-scaling-stroke"
              />
            </g>
          ))}
        </svg>
        {(visible || !last) && (
          <div className={s.cursor} style={{ left: `${x(index)}%` }}>
            {lines.map(({ key, top }) => (
              <i key={key} className={s[key]} style={{ top: `${top}%` }} />
            ))}
          </div>
        )}
        <input
          type="range"
          min={0}
          max={last}
          value={index}
          aria-label="Динамика сообщений и нарушений"
          aria-valuetext={summary}
          data-testid="dashboard-chart"
          onFocus={() => setVisible(true)}
          onBlur={() => setVisible(false)}
          onChange={(event) => {
            setIndex(event.target.valueAsNumber);
            setVisible(true);
          }}
          onPointerDown={() => setVisible(true)}
          onPointerMove={(event) => {
            if (event.pointerType !== "mouse" || event.buttons) return;
            const rect = event.currentTarget.getBoundingClientRect();
            setIndex(
              Math.round(last * Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width))),
            );
            setVisible(true);
          }}
          onPointerLeave={(event) => {
            if (event.pointerType === "mouse" && !event.currentTarget.matches(":focus-visible"))
              setVisible(false);
          }}
          onKeyDown={(event) => {
            if (event.key === "Escape") setVisible(false);
          }}
        />
      </div>
      <div className={s.ticks}>
        {[...ticks].map((i) => (
          <span key={series[i].bucket}>{date(i)}</span>
        ))}
      </div>
      <div className={s.hint}>
        {visible ? (
          <span role="tooltip" data-testid="dashboard-tooltip">
            {summary}
          </span>
        ) : (
          "Время UTC · Коснитесь графика или используйте стрелки ← →"
        )}
      </div>
    </div>
  );
}
