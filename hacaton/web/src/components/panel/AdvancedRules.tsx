import type { AdvancedSettings } from "../../panel-types";

export const defaults: AdvancedSettings = {
  vision_enabled: false,
  stt_enabled: false,
  stickers_enabled: false,
  trust_threshold: 50,
  sticker_ttl_days: 7,
  delete_types: [],
  warn_threshold: 0,
  warn_action: "mute",
  warn_minutes: 60,
  night_enabled: false,
  night_start: 23,
  night_end: 7,
  utc_offset: 0,
  captcha_enabled: false,
  sandbox_minutes: 0,
  join_check_enabled: false,
  moderation_preset: "custom",
  incident_cards_in_group: false,
};

const limits = {
  trust_threshold: ["Порог доверия", 0, 100],
  sticker_ttl_days: ["Срок хранения оценки стикера, дней", 1, 365],
  warn_threshold: ["Предупреждений до наказания (0 — отключено)", 0, 100],
  warn_minutes: ["Длительность мута, мин", 1, 525600],
  night_start: ["Час начала блокировки", 0, 23],
  night_end: ["Час снятия блокировки", 0, 23],
  utc_offset: ["Смещение от UTC, ч", -12, 14],
  sandbox_minutes: ["Песочница для новичков, мин (0 — отключена)", 0, 10080],
} as const;

const deleteTypes = {
  photo: "Фото",
  video: "Видео",
  voice: "Голосовые сообщения",
  video_note: "Видеокружки",
  audio: "Аудио",
  document: "Документы",
  sticker: "Стикеры",
  animation: "Анимации",
  link: "Ссылки",
  forward: "Пересылки",
  contact: "Контакты",
  location: "Геопозиции",
  poll: "Опросы",
  channel: "Публикации каналов",
  inline_bot: "Сообщения через встроенных ботов",
  command: "Команды",
  custom_emoji: "Пользовательские эмодзи",
  game: "Игры",
  join: "Уведомления о вступлении",
  leave: "Уведомления о выходе",
};

export function advancedError(value: AdvancedSettings) {
  for (const key of Object.keys(limits) as (keyof typeof limits)[]) {
    const [label, min, max] = limits[key];
    if (!Number.isInteger(value[key]) || value[key] < min || value[key] > max)
      return `${label}: укажите целое число от ${min} до ${max}.`;
  }
  if (value.night_enabled && value.night_start === value.night_end)
    return "Укажите разные часы начала и окончания ночной блокировки.";
  return "";
}

export function AdvancedRules({
  value,
  onChange,
}: {
  value: AdvancedSettings;
  onChange: (value: AdvancedSettings) => void;
}) {
  function number(key: keyof typeof limits) {
    const [label, min, max] = limits[key];
    return (
      <label>
        {label} · {min}…{max}
        <input
          id={`advanced-${key}`}
          type="number"
          min={min}
          max={max}
          value={Number.isNaN(value[key]) ? "" : value[key]}
          onChange={(e) => onChange({ ...value, [key]: e.target.valueAsNumber })}
        />
      </label>
    );
  }
  function toggle(key: Extract<keyof AdvancedSettings, `${string}_enabled`>, label: string) {
    return (
      <label>
        <input
          id={`advanced-${key}`}
          type="checkbox"
          checked={value[key]}
          onChange={(e) => onChange({ ...value, [key]: e.target.checked })}
        />
        {label}
      </label>
    );
  }
  return (
    <>
      <div className="form-section">
        <h3>Проверка медиа и доверие</h3>
        <p className="inline-note">
          Для анализа медиа могут передаваться провайдеру ИИ. Модели настраиваются в разделе ИИ.
        </p>
        <div className="checkbox-row">
          {toggle("vision_enabled", "Анализ изображений (Vision)")}
          {toggle("stt_enabled", "Распознавание речи (STT)")}
          {toggle("stickers_enabled", "Проверка стикеров")}
        </div>
        <div className="form-grid mt-12">
          {number("trust_threshold")}
          {number("sticker_ttl_days")}
        </div>
        <h3>Автоматическое удаление по типу сообщения</h3>
        <div className="cat-check-grid">
          {Object.entries(deleteTypes).map(([type, label]) => (
            <label key={type}>
              <input
                type="checkbox"
                id={`delete-${type}`}
                checked={value.delete_types.includes(type)}
                onChange={(e) =>
                  onChange({
                    ...value,
                    delete_types: e.target.checked
                      ? [...value.delete_types, type]
                      : value.delete_types.filter((item) => item !== type),
                  })
                }
              />
              {label}
            </label>
          ))}
        </div>
      </div>
      <div className="form-section">
        <h3>Накопленные предупреждения</h3>
        <div className="form-grid">
          {number("warn_threshold")}
          <label>
            Действие при достижении порога
            <select
              id="advanced-warn_action"
              value={value.warn_action}
              onChange={(e) =>
                onChange({ ...value, warn_action: e.target.value === "ban" ? "ban" : "mute" })
              }
            >
              <option value="mute">Мут</option>
              <option value="ban">Бан</option>
            </select>
          </label>
          {number("warn_minutes")}
        </div>
      </div>
      <div className="form-section">
        <h3>Ночная блокировка чата</h3>
        <div className="checkbox-row">
          {toggle("night_enabled", "Закрывать и открывать чат по расписанию")}
        </div>
        <div className="form-grid mt-12">
          {number("night_start")}
          {number("night_end")}
          {number("utc_offset")}
        </div>
        <h3>Защита при вступлении</h3>
        <div className="checkbox-row">
          {toggle("captcha_enabled", "Капча с кнопкой для новичков")}
          {toggle("join_check_enabled", "Автоматическая проверка заявок на вступление")}
        </div>
        <div className="form-grid mt-12">{number("sandbox_minutes")}</div>
      </div>
    </>
  );
}
