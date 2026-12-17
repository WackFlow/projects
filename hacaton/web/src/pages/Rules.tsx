import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ALL_CATEGORIES, ApiError, api, categoryLabel, clearToken } from "../api";
import { AdvancedRules, advancedError, defaults } from "../components/panel/AdvancedRules";
import { PolicyTools } from "../components/panel/UsagePanel";
import { useConsole } from "../layouts/ConsoleLayout";
import { chatRank, fullAccess, scopedModerator } from "../panel-access";
import type { PanelChat, PunishmentStage } from "../panel-types";

function parseStopWords(raw: string): string[] {
  return raw
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/;
const EXTERNAL_PROVIDERS = [
  { value: "cas", label: "cas — сторонний антиспам-сервис" },
  { value: "lols", label: "lols — внешняя проверка по ключу" },
];

export function Rules() {
  const navigate = useNavigate();
  const { activeOrgId, organizations, me } = useConsole();
  const org = organizations.find((item) => item.id === activeOrgId);
  const [params, setParams] = useSearchParams();
  const requestedId = Number(params.get("chat"));
  const [items, setChats] = useState<PanelChat[]>([]);
  const chats = scopedModerator(me) ? items.filter((chat) => chatRank(me, chat) >= 3) : items;
  const [advanced, setAdvanced] = useState(defaults);
  const [dirty, setDirty] = useState(false);
  const [copying, setCopying] = useState(false);
  const [mode, setMode] = useState("review");
  const [shadow, setShadow] = useState(false);
  const [review, setReview] = useState("");
  const [block, setBlock] = useState("");
  const [allow, setAllow] = useState("");
  const [categories, setCategories] = useState<string[]>([]);
  const [links, setLinks] = useState<Record<string, unknown>>({});
  const [stages, setStages] = useState<PunishmentStage[]>([]);

  // Текстовые правила
  const [customRules, setCustomRules] = useState("");
  const [rulesText, setRulesText] = useState("");
  const [welcomeText, setWelcomeText] = useState("");
  const [stopWords, setStopWords] = useState("");

  // Фильтры типов контента
  const [cfForwards, setCfForwards] = useState(false);
  const [cfChannelPosts, setCfChannelPosts] = useState(false);
  const [cfStickers, setCfStickers] = useState(false);
  const [cfLinks, setCfLinks] = useState(false);
  const [cfAutoUnpin, setCfAutoUnpin] = useState(false);
  const [stickerPacks, setStickerPacks] = useState("");

  // Фейс-контроль и умная капча
  const [fcEnabled, setFcEnabled] = useState(false);
  const [fcCaptchaEnabled, setFcCaptchaEnabled] = useState(false);
  const [fcBlockFolder, setFcBlockFolder] = useState(false);
  const [fcCaptchaTimeout, setFcCaptchaTimeout] = useState(60);
  const [fcMediumThreshold, setFcMediumThreshold] = useState(40);
  const [fcHighThreshold, setFcHighThreshold] = useState(70);
  const [fcExternalEnabled, setFcExternalEnabled] = useState(false);
  const [fcProviders, setFcProviders] = useState<string[]>([]);
  const [lolsKeyConfigured, setLolsKeyConfigured] = useState(false);
  const [lolsKey, setLolsKey] = useState("");
  const [clearLolsKey, setClearLolsKey] = useState(false);

  // Ночной режим / анти-рейд
  const [arEnabled, setArEnabled] = useState(false);
  const [arJoinsPerMinute, setArJoinsPerMinute] = useState(20);
  const [arDuplicateThreshold, setArDuplicateThreshold] = useState(3);
  const [arProtectionTtl, setArProtectionTtl] = useState("");
  const [nightEnabled, setNightEnabled] = useState(false);
  const [nightStart, setNightStart] = useState("23:00");
  const [nightEnd, setNightEnd] = useState("07:00");
  const [nightRestrictNew, setNightRestrictNew] = useState(false);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saveSuccess, setSaveSuccess] = useState("");

  const loadChats = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await api<{ items: PanelChat[] }>("/api/panel/chats");
      setChats(data.items);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить чаты");
    } finally {
      setLoading(false);
    }
  }, [navigate]);

  useEffect(() => {
    void loadChats();
  }, [loadChats]);

  const selectedChat = params.has("chat")
    ? chats.find((chat) => chat.id === requestedId)
    : chats[0];
  const canEdit =
    org?.status === "approved" &&
    !org.is_demo &&
    selectedChat?.status === "active" &&
    (me.role === "admin" || chatRank(me, selectedChat) >= 3);

  const canCopy =
    canEdit &&
    me.role === "owner" &&
    fullAccess(me) &&
    chats.some((chat) => chat.id !== selectedChat.id && chat.status === "active");

  async function copyRules() {
    if (!selectedChat || !canCopy || saving || copying || loading || dirty) return;
    if (
      !window.confirm(
        `Заменить правила и режим модерации во всех остальных активных чатах организации «${org.name} #${org.id}» сохранёнными настройками чата «${selectedChat.title || selectedChat.external_id}»? Ключи и права доступа не копируются.`,
      )
    )
      return;
    setCopying(true);
    setSaveError("");
    setSaveSuccess("");
    try {
      const { copied } = await api<{ copied: number }>(
        `/api/panel/chats/${selectedChat.id}/copy-to-org`,
        { method: "POST" },
      );
      setSaveSuccess(`Правила скопированы. Обновлено чатов: ${copied}.`);
      setChats([]);
      await loadChats();
    } catch {
      setSaveError("Не удалось скопировать правила. Проверьте права и обновите список чатов.");
    } finally {
      setCopying(false);
    }
  }

  function onChatChange(nextId: number) {
    setParams({ chat: String(nextId) }, { replace: true });
    setSaveError("");
    setSaveSuccess("");
  }

  useEffect(() => {
    if (!selectedChat) return;
    const st = selectedChat.settings;
    setDirty(false);
    setAdvanced({ ...defaults, ...st.advanced });
    setMode(selectedChat.mode);
    setShadow(!!selectedChat.shadow_mode);
    setReview(String(st.review_threshold));
    setBlock(String(st.block_threshold));
    setAllow((st.whitelist ?? []).join(", "));
    setCategories(st.enabled_categories ?? ALL_CATEGORIES);
    setLinks(st.link_policy ?? {});
    setStages(
      Array.isArray(st.punishment_matrix) && st.punishment_matrix.length
        ? st.punishment_matrix
        : [
            { strike: 1, action: "warn" },
            { strike: 2, action: "mute", minutes: 60 },
            { strike: 3, action: "ban" },
          ],
    );
    setCustomRules(st.custom_rules_text ?? "");
    setRulesText(st.rules_text ?? "");
    setWelcomeText(st.welcome_text ?? "");
    setStopWords((st.stop_words ?? []).join(", "));

    const cf = st.content_filters ?? null;
    setCfForwards(cf?.forwards ?? false);
    setCfChannelPosts(cf?.channel_posts ?? false);
    setCfStickers(cf?.stickers ?? false);
    setCfLinks(cf?.links ?? false);
    setCfAutoUnpin(cf?.auto_unpin_channel_comments ?? false);
    setStickerPacks((cf?.sticker_packs ?? []).join(", "));

    const fc = st.face_control ?? null;
    setFcEnabled(fc?.enabled ?? false);
    setFcCaptchaEnabled(fc?.captcha_enabled ?? false);
    setFcBlockFolder(fc?.block_folder_invites ?? false);
    setFcCaptchaTimeout(
      typeof fc?.captcha_timeout_seconds === "number" ? fc.captcha_timeout_seconds : 60,
    );
    setFcMediumThreshold(typeof fc?.medium_threshold === "number" ? fc.medium_threshold : 40);
    setFcHighThreshold(typeof fc?.high_threshold === "number" ? fc.high_threshold : 70);
    setFcExternalEnabled(fc?.external_check_enabled ?? false);
    setFcProviders(Array.isArray(fc?.external_providers) ? fc.external_providers : []);
    setLolsKeyConfigured(Boolean(fc?.lols_api_key_configured ?? st.lols_api_key_configured));
    setLolsKey("");
    setClearLolsKey(false);

    const ar = asRecord(st.antiraid);
    setArEnabled(ar.enabled === true);
    setArJoinsPerMinute(typeof ar.joins_per_minute === "number" ? ar.joins_per_minute : 20);
    setArDuplicateThreshold(
      typeof ar.duplicate_threshold === "number" ? ar.duplicate_threshold : 3,
    );
    setArProtectionTtl(
      typeof ar.protection_ttl_seconds === "number" ? String(ar.protection_ttl_seconds) : "",
    );
    const night = asRecord(ar.night_mode);
    setNightEnabled(night.enabled === true);
    setNightStart(typeof night.start === "string" && night.start ? night.start : "23:00");
    setNightEnd(typeof night.end === "string" && night.end ? night.end : "07:00");
    setNightRestrictNew(night.restrict_new === true);
  }, [selectedChat]);

  function toggleProvider(provider: string) {
    setFcProviders((prev) =>
      prev.includes(provider) ? prev.filter((item) => item !== provider) : [...prev, provider],
    );
  }

  async function save() {
    if (!selectedChat || !canEdit || saving || copying) return;
    setSaveError("");
    setSaveSuccess("");

    if (
      !review ||
      !block ||
      !Number.isInteger(Number(review)) ||
      !Number.isInteger(Number(block)) ||
      Number(review) < 0 ||
      Number(block) > 100 ||
      Number(review) > Number(block)
    ) {
      setSaveError("Пороги: 0 ≤ проверка ≤ блокировка ≤ 100, только целые числа.");
      return;
    }
    if (
      stages.some(
        (stage, index) =>
          !Number.isInteger(stage.strike) ||
          (index === 0 ? stage.strike !== 1 : stage.strike <= stages[index - 1].strike) ||
          (stage.action === "mute" &&
            (!stage.minutes || !Number.isInteger(stage.minutes) || stage.minutes < 1)),
      )
    ) {
      setSaveError(
        "Начните с нарушения 1, далее укажите возрастающие номера и целое положительное время мута.",
      );
      return;
    }

    const invalid = advancedError(advanced);
    if (invalid) {
      setSaveError(invalid);
      return;
    }
    const timeout = Number(fcCaptchaTimeout);
    if (!Number.isInteger(timeout) || timeout < 15 || timeout > 900) {
      setSaveError("captcha_timeout_seconds должен быть целым числом от 15 до 900");
      return;
    }
    const medium = Number(fcMediumThreshold);
    const high = Number(fcHighThreshold);
    if (
      !Number.isFinite(medium) ||
      !Number.isFinite(high) ||
      medium < 0 ||
      high > 100 ||
      medium < 0 ||
      high < 0 ||
      medium > 100 ||
      high > 100
    ) {
      setSaveError("Пороги риска должны быть числами в диапазоне 0..100");
      return;
    }
    if (medium > high) {
      setSaveError("medium_threshold не может быть больше high_threshold");
      return;
    }

    const joinsPerMinute = Number(arJoinsPerMinute);
    if (!Number.isInteger(joinsPerMinute) || joinsPerMinute < 1) {
      setSaveError("joins_per_minute должен быть целым числом больше 0");
      return;
    }
    const duplicateThreshold = Number(arDuplicateThreshold);
    if (!Number.isInteger(duplicateThreshold) || duplicateThreshold < 1) {
      setSaveError("duplicate_threshold должен быть целым числом больше 0");
      return;
    }
    let protectionTtl: number | null = null;
    if (arProtectionTtl.trim() !== "") {
      const ttl = Number(arProtectionTtl);
      if (!Number.isInteger(ttl) || ttl < 1) {
        setSaveError("protection_ttl_seconds должен быть целым числом больше 0");
        return;
      }
      protectionTtl = ttl;
    }
    if (!TIME_RE.test(nightStart) || !TIME_RE.test(nightEnd)) {
      setSaveError("Время ночного режима должно быть в формате HH:MM (например, 23:00)");
      return;
    }

    const existingAntiraid = asRecord(selectedChat.settings.antiraid);
    const existingNight = asRecord(existingAntiraid.night_mode);
    const antiraid: Record<string, unknown> = {
      ...existingAntiraid,
      enabled: arEnabled,
      joins_per_minute: joinsPerMinute,
      duplicate_threshold: duplicateThreshold,
      night_mode: {
        ...existingNight,
        enabled: nightEnabled,
        start: nightStart,
        end: nightEnd,
        restrict_new: nightRestrictNew,
      },
    };
    if (protectionTtl !== null) {
      antiraid.protection_ttl_seconds = protectionTtl;
    }

    const settingsPayload: Record<string, unknown> = {
      advanced,
      enabled_categories: categories,
      review_threshold: Number(review),
      block_threshold: Number(block),
      punishment_matrix: stages,
      whitelist: parseStopWords(allow),
      link_policy: links,
      custom_rules_text: customRules,
      rules_text: rulesText,
      welcome_text: welcomeText,
      stop_words: parseStopWords(stopWords),
      content_filters: {
        forwards: cfForwards,
        channel_posts: cfChannelPosts,
        stickers: cfStickers,
        links: cfLinks,
        auto_unpin_channel_comments: cfAutoUnpin,
        sticker_packs: parseStopWords(stickerPacks),
      },
      face_control: {
        enabled: fcEnabled,
        captcha_enabled: fcCaptchaEnabled,
        block_folder_invites: fcBlockFolder,
        captcha_timeout_seconds: timeout,
        medium_threshold: medium,
        high_threshold: high,
        external_check_enabled: fcExternalEnabled,
        external_providers: fcProviders,
      },
      antiraid,
    };

    if (!scopedModerator(me) && clearLolsKey) {
      settingsPayload.clear_lols_api_key = true;
    } else if (!scopedModerator(me) && lolsKey.trim() !== "") {
      settingsPayload.lols_api_key = lolsKey.trim();
    }

    setSaving(true);
    try {
      const updated = await api<PanelChat>(`/api/panel/chats/${selectedChat.id}`, {
        method: "PATCH",
        body: JSON.stringify({ mode, shadow_mode: shadow, settings: settingsPayload }),
      });
      setChats((prev) => prev.map((chat) => (chat.id === updated.id ? updated : chat)));
      const fc = updated.settings.face_control;
      setLolsKeyConfigured(
        Boolean(fc?.lols_api_key_configured ?? updated.settings.lols_api_key_configured),
      );
      setSaveSuccess(`Настройки сохранены · policy_version ${updated.policy_version}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setSaveError(err instanceof Error ? err.message : "Не удалось сохранить правила");
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Правила и санкции</h1>
          <p>
            Текстовые правила, стоп-слова, фильтры контента, фейс-контроль и анти-рейд для
            выбранного чата.
          </p>
        </div>
        <button
          type="button"
          disabled={saving || loading || copying}
          className="btn btn-ghost btn-small"
          onClick={() => void loadChats()}
        >
          Обновить
        </button>
      </div>

      {error && <div className="banner banner-danger">{error}</div>}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем чаты...
        </div>
      )}

      {!loading && !error && chats.length === 0 && (
        <div className="empty-state">
          <h3>Нет подключённых чатов</h3>
          <p>Сначала подключите чат в разделе «Чаты».</p>
          <Link to="/app/chats" className="btn btn-primary btn-small">
            Перейти к чатам
          </Link>
        </div>
      )}

      {chats.length > 0 && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <div className="full">
            <label className="field-label" htmlFor="rules-chat-select">
              Чат
            </label>
            <select
              id="rules-chat-select"
              value={selectedChat?.id ?? ""}
              disabled={saving || loading || copying}
              onChange={(event) => onChatChange(Number(event.target.value))}
            >
              {!selectedChat && (
                <option value="" disabled>
                  Чат недоступен — выберите другой
                </option>
              )}
              {chats.map((chat) => (
                <option key={chat.id} value={chat.id}>
                  {chat.title || "Без названия"} · {chat.platform} / {chat.external_id}
                </option>
              ))}
            </select>
          </div>

          {selectedChat && !canEdit && (
            <p className="banner">
              Только просмотр. Для редактирования нужен активный чат и права администратора
              одобренной организации.
            </p>
          )}
          <fieldset
            style={{ border: 0, padding: 0, minWidth: 0 }}
            disabled={!canEdit || saving || loading || copying}
            onChange={() => {
              setDirty(true);
              setSaveSuccess("");
            }}
          >
            <div className="form-grid">
              {selectedChat && (
                <>
                  <div className="full">
                    <div className="tag-row" style={{ marginBottom: 10 }}>
                      <span className="badge">policy_version: {selectedChat.policy_version}</span>
                      {org?.shadow_mode && (
                        <span className="badge badge-warn">
                          Теневой режим включён для всей организации
                        </span>
                      )}
                    </div>
                  </div>
                  <label>
                    Профиль модерации
                    <select
                      id="rules-preset"
                      value={advanced.moderation_preset}
                      onChange={(e) => {
                        const soft = e.target.value === "soft";
                        setAdvanced({ ...advanced, moderation_preset: soft ? "soft" : "custom" });
                        if (soft) {
                          setMode("auto");
                          setReview("40");
                          setBlock("85");
                          setCategories(ALL_CATEGORIES);
                        }
                      }}
                    >
                      <option value="custom">Свои настройки</option>
                      <option value="soft">Мягкий</option>
                    </select>
                  </label>
                  <div className="checkbox-row">
                    <label>
                      <input
                        id="rules-incident-cards"
                        type="checkbox"
                        checked={advanced.incident_cards_in_group}
                        onChange={(e) =>
                          setAdvanced({ ...advanced, incident_cards_in_group: e.target.checked })
                        }
                      />
                      Показывать карточки инцидентов в группе
                    </label>
                  </div>
                  {advanced.moderation_preset === "soft" && (
                    <p className="full inline-note">
                      Блокировка от 85 баллов: угрозы, призывы к самоповреждению, наркотики,
                      мошенничество и разжигание ненависти. Бытовой мат — только в журнале панели.
                    </p>
                  )}
                  <label>
                    Режим модерации
                    <select id="rules-mode" value={mode} onChange={(e) => setMode(e.target.value)}>
                      <option value="off">Выключено</option>
                      <option value="review">Ручная проверка</option>
                      <option value="auto">Автоматические санкции</option>
                    </select>
                  </label>
                  <div className="checkbox-row">
                    <label>
                      <input
                        type="checkbox"
                        checked={shadow}
                        onChange={(e) => setShadow(e.target.checked)}
                      />
                      Теневой режим чата — записывать решения без санкций
                    </label>
                  </div>
                  <label>
                    Порог проверки (0–100)
                    <input
                      type="number"
                      min={0}
                      max={100}
                      value={review}
                      onChange={(e) => setReview(e.target.value)}
                    />
                  </label>
                  <label>
                    Порог блокировки (0–100)
                    <input
                      type="number"
                      min={0}
                      max={100}
                      value={block}
                      disabled={advanced.moderation_preset === "soft"}
                      onChange={(e) => setBlock(e.target.value)}
                    />
                  </label>
                  <div className="full">
                    <h3>Санкции за повторные нарушения</h3>
                    <p className="inline-note">
                      В автоматическом режиме сообщение удаляется. Выберите дополнительную меру
                      начиная с указанного номера нарушения. Одно удаление не добавляет страйк.
                      Возможности зависят от платформы.
                    </p>
                    {stages.map((stage, index) => {
                      const update = (next: PunishmentStage) =>
                        setStages(stages.map((item, i) => (i === index ? next : item)));
                      return (
                        <div className="inline-actions" key={`stage-${index}`}>
                          <label>
                            Нарушение
                            <input
                              type="number"
                              min={1}
                              disabled={!index}
                              value={stage.strike || ""}
                              onChange={(e) => update({ ...stage, strike: Number(e.target.value) })}
                            />
                          </label>
                          <label>
                            Санкция
                            <select
                              value={stage.action}
                              onChange={(e) =>
                                update({
                                  strike: stage.strike,
                                  action: e.target.value,
                                  ...(e.target.value === "mute" ? { minutes: 60 } : {}),
                                })
                              }
                            >
                              <option value="warn">Предупреждение</option>
                              <option value="delete">Только удаление</option>
                              <option value="mute">Мут</option>
                              <option value="kick">Исключение</option>
                              <option value="ban">Бан</option>
                            </select>
                          </label>
                          {stage.action === "mute" && (
                            <label>
                              Минуты мута
                              <input
                                type="number"
                                min={1}
                                value={stage.minutes || ""}
                                onChange={(e) =>
                                  update({ ...stage, minutes: Number(e.target.value) })
                                }
                              />
                            </label>
                          )}
                          {!!index && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-small"
                              onClick={() => {
                                setDirty(true);
                                setStages(stages.filter((_, i) => i !== index));
                              }}
                            >
                              Убрать ступень
                            </button>
                          )}
                        </div>
                      );
                    })}
                    <button
                      type="button"
                      className="btn btn-ghost btn-small mt-12"
                      onClick={() => {
                        setDirty(true);
                        setStages([
                          ...stages,
                          { strike: stages[stages.length - 1].strike + 1, action: "warn" },
                        ]);
                      }}
                    >
                      Добавить ступень
                    </button>
                    <h3>Категории проверки</h3>
                    <div className="cat-check-grid">
                      {ALL_CATEGORIES.map((category) => (
                        <label key={category}>
                          <input
                            type="checkbox"
                            checked={categories.includes(category)}
                            onChange={(e) =>
                              setCategories(
                                e.target.checked
                                  ? [...categories, category]
                                  : categories.filter((item) => item !== category),
                              )
                            }
                          />
                          {categoryLabel(category)}
                        </label>
                      ))}
                    </div>
                    <div className="checkbox-row">
                      <label>
                        <input
                          type="checkbox"
                          checked={!!links.allow_invites}
                          onChange={(e) => setLinks({ ...links, allow_invites: e.target.checked })}
                        />
                        Разрешать ссылки-приглашения
                      </label>
                      <label>
                        <input
                          type="checkbox"
                          checked={links.deny_shorteners !== false}
                          onChange={(e) =>
                            setLinks({ ...links, deny_shorteners: e.target.checked })
                          }
                        />
                        Запрещать сокращённые ссылки
                      </label>
                    </div>
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="rules-custom">
                      Что разрешено и запрещено — инструкции для LLM-судьи
                    </label>
                    <textarea
                      id="rules-custom"
                      rows={5}
                      maxLength={4000}
                      value={customRules}
                      onChange={(event) => setCustomRules(event.target.value)}
                      placeholder="Запрещено публиковать реферальные ссылки и рекламу без согласования администрации."
                    />
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="rules-text">
                      Правила для участников (/rules)
                    </label>
                    <textarea
                      id="rules-text"
                      rows={5}
                      value={rulesText}
                      onChange={(event) => setRulesText(event.target.value)}
                      placeholder="Текст правил, который бот показывает участникам."
                    />
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="rules-welcome">
                      Приветствие новых участников
                    </label>
                    <textarea
                      id="rules-welcome"
                      rows={3}
                      value={welcomeText}
                      onChange={(event) => setWelcomeText(event.target.value)}
                    />
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="rules-stop-words">
                      Стоп-слова и фразы — через запятую или с новой строки
                    </label>
                    <textarea
                      id="rules-stop-words"
                      rows={3}
                      value={stopWords}
                      onChange={(event) => setStopWords(event.target.value)}
                      placeholder="казино, ставки, промокод"
                    />
                    <label className="field-label" htmlFor="rules-allow">
                      Белый список участников — ID или имена пользователей через запятую
                    </label>
                    <textarea
                      id="rules-allow"
                      rows={2}
                      value={allow}
                      onChange={(e) => setAllow(e.target.value)}
                    />
                  </div>
                </>
              )}
            </div>

            {selectedChat && (
              <>
                <AdvancedRules value={advanced} onChange={setAdvanced} />
                <div className="form-section">
                  <h3>Фейс-контроль и умная капча</h3>
                  <p className="inline-note">
                    Локальная оценка возраста/риска профиля выполняется без внешних запросов.
                    Внешняя проверка при недоступности провайдера работает fail-open и не блокирует
                    вступление.
                  </p>
                  <div className="checkbox-row">
                    <label>
                      <input
                        type="checkbox"
                        checked={fcEnabled}
                        onChange={(event) => setFcEnabled(event.target.checked)}
                      />
                      enabled — включить фейс-контроль
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={fcCaptchaEnabled}
                        onChange={(event) => setFcCaptchaEnabled(event.target.checked)}
                      />
                      captcha_enabled — умная капча
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={fcBlockFolder}
                        onChange={(event) => setFcBlockFolder(event.target.checked)}
                      />
                      block_folder_invites — блокировать вступления по папкам
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={fcExternalEnabled}
                        onChange={(event) => setFcExternalEnabled(event.target.checked)}
                      />
                      external_check_enabled — внешняя проверка
                    </label>
                  </div>

                  <div className="form-grid mt-12">
                    <div>
                      <label className="field-label" htmlFor="fc-captcha-timeout">
                        captcha_timeout_seconds (15–900)
                      </label>
                      <input
                        id="fc-captcha-timeout"
                        type="number"
                        min={15}
                        max={900}
                        value={fcCaptchaTimeout}
                        onChange={(event) => setFcCaptchaTimeout(Number(event.target.value))}
                      />
                    </div>
                    <div>
                      <label className="field-label" htmlFor="fc-medium">
                        medium_threshold (0–100)
                      </label>
                      <input
                        id="fc-medium"
                        type="number"
                        min={0}
                        max={100}
                        value={fcMediumThreshold}
                        onChange={(event) => setFcMediumThreshold(Number(event.target.value))}
                      />
                    </div>
                    <div>
                      <label className="field-label" htmlFor="fc-high">
                        high_threshold (0–100)
                      </label>
                      <input
                        id="fc-high"
                        type="number"
                        min={0}
                        max={100}
                        value={fcHighThreshold}
                        onChange={(event) => setFcHighThreshold(Number(event.target.value))}
                      />
                    </div>
                  </div>
                  <p className="inline-note">
                    medium_threshold не может быть больше high_threshold.
                  </p>

                  <div className="mt-12">
                    <span className="field-label">external_providers — внешние провайдеры</span>
                    <div className="cat-check-grid">
                      {EXTERNAL_PROVIDERS.map((provider) => (
                        <label key={provider.value}>
                          <input
                            type="checkbox"
                            checked={fcProviders.includes(provider.value)}
                            onChange={() => toggleProvider(provider.value)}
                          />
                          {provider.label}
                        </label>
                      ))}
                    </div>
                  </div>

                  {!scopedModerator(me) && (
                    <div className="lols-key-box mt-12">
                      <div>
                        <label className="field-label" htmlFor="rules-lols-key">
                          lols_api_key — BYOK ключ (только на запись)
                        </label>
                        <input
                          id="rules-lols-key"
                          type="password"
                          autoComplete="new-password"
                          value={lolsKey}
                          disabled={clearLolsKey}
                          onChange={(event) => setLolsKey(event.target.value)}
                          placeholder={
                            lolsKeyConfigured
                              ? "Ключ сохранён — введите новый для замены"
                              : "Введите ключ LOLS"
                          }
                        />
                        <p className="inline-note">
                          Сохранённый ключ никогда не показывается и не возвращается API. Пустое
                          поле не меняет ключ.
                        </p>
                      </div>
                      <div className="lols-key-status">
                        <span className={lolsKeyConfigured ? "badge badge-ok" : "badge"}>
                          {lolsKeyConfigured ? "ключ сохранён" : "ключ не задан"}
                        </span>
                        {lolsKeyConfigured && (
                          <label className="checkbox-inline">
                            <input
                              type="checkbox"
                              checked={clearLolsKey}
                              onChange={(event) => setClearLolsKey(event.target.checked)}
                            />
                            Очистить сохранённый ключ
                          </label>
                        )}
                      </div>
                    </div>
                  )}
                </div>

                <div className="form-section">
                  <h3>Фильтры типов контента</h3>
                  <p className="inline-note">
                    Управляет тем, какие типы контента бот проверяет или ограничивает в чате.
                  </p>
                  <div className="cat-check-grid">
                    <label>
                      <input
                        type="checkbox"
                        checked={cfForwards}
                        onChange={(event) => setCfForwards(event.target.checked)}
                      />
                      forwards — пересылки
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={cfChannelPosts}
                        onChange={(event) => setCfChannelPosts(event.target.checked)}
                      />
                      channel_posts — посты каналов
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={cfStickers}
                        onChange={(event) => setCfStickers(event.target.checked)}
                      />
                      stickers — стикеры
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={cfLinks}
                        onChange={(event) => setCfLinks(event.target.checked)}
                      />
                      links — ссылки
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={cfAutoUnpin}
                        onChange={(event) => setCfAutoUnpin(event.target.checked)}
                      />
                      auto_unpin_channel_comments — авто-открепление комментариев каналов
                    </label>
                  </div>
                  <div className="mt-12">
                    <label className="field-label" htmlFor="rules-sticker-packs">
                      sticker_packs — стоп-наборы стикеров через запятую
                    </label>
                    <input
                      id="rules-sticker-packs"
                      type="text"
                      value={stickerPacks}
                      onChange={(event) => setStickerPacks(event.target.value)}
                      placeholder="spam_pack, scam_stickers"
                    />
                    <p className="inline-note">
                      Названия или ссылки на стикер-паки, которые считаются нежелательными.
                    </p>
                  </div>
                </div>

                <div className="form-section">
                  <h3>Анти-рейд и ночные ограничения для новичков</h3>
                  <div className="checkbox-row">
                    <label>
                      <input
                        type="checkbox"
                        checked={arEnabled}
                        onChange={(event) => setArEnabled(event.target.checked)}
                      />
                      Включить автоматическую защиту от рейдов и флуда
                    </label>
                  </div>
                  <p className="inline-note">
                    Порог вступлений в минуту для детекции волны, защита от дублирующихся инвайтов и
                    ограничения в ночное время. Остальные ключи antiraid сохраняются автоматически.
                  </p>
                  <div className="form-grid">
                    <div>
                      <label className="field-label" htmlFor="ar-joins-per-minute">
                        joins_per_minute — порог вступлений в минуту
                      </label>
                      <input
                        id="ar-joins-per-minute"
                        type="number"
                        min={1}
                        value={arJoinsPerMinute}
                        onChange={(event) => setArJoinsPerMinute(Number(event.target.value))}
                      />
                    </div>
                    <div>
                      <label className="field-label" htmlFor="ar-duplicate">
                        duplicate_threshold — порог дубликатов
                      </label>
                      <input
                        id="ar-duplicate"
                        type="number"
                        min={1}
                        value={arDuplicateThreshold}
                        onChange={(event) => setArDuplicateThreshold(Number(event.target.value))}
                      />
                    </div>
                    <div>
                      <label className="field-label" htmlFor="ar-protection-ttl">
                        protection_ttl_seconds — TTL защиты, сек (если используется)
                      </label>
                      <input
                        id="ar-protection-ttl"
                        type="number"
                        min={1}
                        value={arProtectionTtl}
                        onChange={(event) => setArProtectionTtl(event.target.value)}
                        placeholder="например, 3600"
                      />
                    </div>
                  </div>

                  <div className="mt-16">
                    <span className="field-label">night_mode — ночной режим</span>
                    <div className="checkbox-row">
                      <label>
                        <input
                          type="checkbox"
                          checked={nightEnabled}
                          onChange={(event) => setNightEnabled(event.target.checked)}
                        />
                        night_mode.enabled — включить ночной режим
                      </label>
                      <label>
                        <input
                          type="checkbox"
                          checked={nightRestrictNew}
                          onChange={(event) => setNightRestrictNew(event.target.checked)}
                        />
                        night_mode.restrict_new — ограничивать новых участников
                      </label>
                    </div>
                    <div className="form-grid mt-12">
                      <div>
                        <label className="field-label" htmlFor="night-start">
                          night_mode.start — начало (HH:MM)
                        </label>
                        <input
                          id="night-start"
                          type="time"
                          value={nightStart}
                          onChange={(event) => setNightStart(event.target.value)}
                        />
                      </div>
                      <div>
                        <label className="field-label" htmlFor="night-end">
                          night_mode.end — окончание (HH:MM)
                        </label>
                        <input
                          id="night-end"
                          type="time"
                          value={nightEnd}
                          onChange={(event) => setNightEnd(event.target.value)}
                        />
                      </div>
                    </div>
                  </div>
                </div>
              </>
            )}
          </fieldset>
          {saveError && (
            <div role="alert" className="error-text">
              {saveError}
            </div>
          )}
          {saveSuccess && <div className="success-text">{saveSuccess}</div>}
          {selectedChat && (
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void save()}
                disabled={saving || loading || copying || !canEdit}
              >
                {saving && <span className="spinner" />}
                {saving ? "Сохраняем..." : "Сохранить настройки"}
              </button>
              {canCopy && (
                <>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    id="copy-to-org"
                    disabled={dirty || saving || loading || copying}
                    onClick={() => void copyRules()}
                  >
                    {copying ? "Копируем…" : "Скопировать правила во все остальные чаты"}
                  </button>
                  {dirty && <span className="muted">Перед копированием сохраните изменения.</span>}
                </>
              )}
              <span className="muted" style={{ fontSize: 12 }}>
                policy_version: {selectedChat.policy_version}
              </span>
            </div>
          )}
          {selectedChat && canEdit && (
            <PolicyTools
              key={selectedChat.id}
              chatId={selectedChat.id}
              onApplied={() => {
                setSaveSuccess("");
                setSaveError("");
                return loadChats();
              }}
            />
          )}
        </div>
      )}
    </>
  );
}
