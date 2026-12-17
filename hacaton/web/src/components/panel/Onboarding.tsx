import type { FormEvent } from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, requestOrganization } from "../../api";
import { maskedTelegram } from "../../format";
import type { MeData } from "../../panel-types";
import { useBrandLinks } from "../../useBrand";
import { BrandMark } from "../BrandMark";

export interface OnboardingOrg {
  id: number;
  name: string;
  status: string;
  is_demo?: boolean;
}

interface OnboardingProps {
  me: MeData;
  org: OnboardingOrg | null;
  approvedOrganizations: OnboardingOrg[];
  onSelectOrganization: (orgId: number) => Promise<void>;
  onRefresh: () => Promise<void>;
  onLogout: () => void;
}

type OnboardingKind = "no_org" | "pending" | "rejected" | "blocked";

function onboardingKind(org: OnboardingOrg | null): OnboardingKind {
  if (!org) return "no_org";
  if (org.status === "pending") return "pending";
  if (org.status === "rejected") return "rejected";
  return "blocked";
}

export function Onboarding({
  me,
  org,
  approvedOrganizations,
  onSelectOrganization,
  onRefresh,
  onLogout,
}: OnboardingProps) {
  const links = useBrandLinks();
  const kind = onboardingKind(org);
  const [name, setName] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [switchingId, setSwitchingId] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const userName = me.user.name || me.user.email || "пользователь";
  const telegramVerified = Boolean(me.user.telegram_id || me.user.telegram_verified);

  async function selectOrganization(orgId: number) {
    setSwitchingId(orgId);
    setError("");
    try {
      await onSelectOrganization(orgId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось переключить организацию");
    } finally {
      setSwitchingId(null);
    }
  }

  async function refresh() {
    setRefreshing(true);
    setError("");
    try {
      await onRefresh();
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Не удалось проверить статус заявки. Попробуйте ещё раз.",
      );
    } finally {
      setRefreshing(false);
    }
  }

  async function submitRequest(event: FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (trimmed.length < 1) {
      setError("Укажите название организации.");
      return;
    }
    if (trimmed.length > 100) {
      setError("Название организации слишком длинное — максимум 100 символов.");
      return;
    }
    setError("");
    setNotice("");
    setSubmitting(true);
    try {
      await requestOrganization(trimmed);
      setName("");
      setNotice("Заявка отправлена на одобрение администратору.");
      await onRefresh();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onLogout();
        return;
      }
      if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
        setError(err.message || "Проверьте название организации и попробуйте снова.");
        return;
      }
      setError(
        err instanceof Error
          ? err.message
          : "Не удалось отправить заявку. Проверьте соединение и попробуйте снова.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  const title =
    kind === "no_org"
      ? "Создайте организацию"
      : kind === "pending"
        ? "Заявка на одобрении"
        : kind === "rejected"
          ? "Заявка отклонена"
          : "Организация недоступна";

  return (
    <main className="container auth-wrap auth-wrap-stack">
      <div className="auth-card onboarding-card">
        <div className="incident-top" style={{ marginBottom: 14 }}>
          <div>
            <span className="eyebrow">{links.brandName}</span>
            <h1 className="mt-12" style={{ marginBottom: 0 }}>
              {title}
            </h1>
          </div>
          <BrandMark size="lg" decorative />
        </div>

        {me.user.is_superadmin && (
          <div className="banner">
            Вы вошли как суперадмин — раздел решений доступен даже без одобренной организации.{" "}
            <Link to="/app/superadmin">Перейти в раздел суперадмина</Link>
          </div>
        )}

        {approvedOrganizations.length > 0 && (
          <div className="banner banner-success">
            <div style={{ marginBottom: 8 }}>У вас уже есть одобренная организация:</div>
            <div className="inline-actions" style={{ marginTop: 0 }}>
              {approvedOrganizations.map((approvedOrg) => (
                <button
                  key={approvedOrg.id}
                  type="button"
                  className="btn btn-primary btn-small"
                  onClick={() => void selectOrganization(approvedOrg.id)}
                  disabled={switchingId !== null}
                >
                  {switchingId === approvedOrg.id
                    ? "Переключаем..."
                    : `Перейти в «${approvedOrg.name} #${approvedOrg.id}»`}
                </button>
              ))}
            </div>
          </div>
        )}

        {notice && (
          <div className="banner banner-success" role="status">
            {notice}
          </div>
        )}

        {kind === "no_org" && (
          <p className="muted">
            Здравствуйте, {userName}. Чтобы открыть консоль, отправьте заявку на создание
            организации. Доступ к чатам, правилам и API-ключам откроется после обязательного
            одобрения администратором — до этого рабочие разделы не загружаются.
          </p>
        )}

        {kind === "pending" && org && (
          <>
            <div className="banner banner-warn">
              <span className="badge badge-warn">На одобрении</span> Организация «{org.name} #
              {org.id}» ожидает решения администратора. Рабочие разделы станут доступны
              автоматически после одобрения.
            </div>
            <p className="muted">
              Мы не отправляем запросы к чатам, инцидентам и настройкам, пока организация не
              одобрена. Проверьте статус через некоторое время — страница обновится без повторного
              входа.
            </p>
            {!telegramVerified && (
              <p className="muted">
                Привяжите Telegram в <Link to="/app/settings">настройках профиля</Link>, чтобы
                получить решение по заявке в боте.
              </p>
            )}
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void refresh()}
                disabled={refreshing}
              >
                {refreshing && <span className="spinner" />}
                {refreshing ? "Проверяем..." : "Проверить статус"}
              </button>
            </div>
          </>
        )}

        {kind === "rejected" && org && (
          <>
            <div className="banner banner-danger">
              <span className="badge badge-danger">Отклонено</span> Заявка на организацию «
              {org.name} #{org.id}» отклонена администратором. Рабочие разделы недоступны.
            </div>
            <p className="muted">
              Если это ошибка или обстоятельства изменились, напишите в{" "}
              <a href={links.supportBot.url} target="_blank" rel="noreferrer">
                @{links.supportBot.username}
              </a>{" "}
              и опишите ситуацию. Также можно проверить статус или отправить новую заявку с другим
              названием — она снова попадёт на одобрение.
            </p>
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => void refresh()}
                disabled={refreshing}
              >
                {refreshing && <span className="spinner" />}
                {refreshing ? "Проверяем..." : "Проверить статус"}
              </button>
            </div>
          </>
        )}

        {(kind === "no_org" || kind === "rejected") && (
          <form onSubmit={submitRequest} style={{ marginTop: 14 }}>
            {kind === "rejected" && <h3>Отправить новую заявку</h3>}
            <div className="form-row">
              <label className="field-label" htmlFor="onboarding-org-name">
                Название организации
              </label>
              <input
                id="onboarding-org-name"
                type="text"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Например, «Сообщество помощи»"
                maxLength={100}
                required
                disabled={submitting}
                autoComplete="organization"
              />
            </div>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting}
              style={{ width: "100%" }}
            >
              {submitting && <span className="spinner" />}
              {submitting ? "Отправляем заявку..." : "Отправить заявку"}
            </button>
          </form>
        )}

        {kind === "blocked" && org && (
          <>
            <div className="banner banner-warn">
              Организация «{org.name} #{org.id}» сейчас недоступна (статус:{" "}
              {org.status || "неизвестен"}).
            </div>
            <p className="muted">
              Обратитесь в поддержку{" "}
              <a href={links.supportBot.url} target="_blank" rel="noreferrer">
                @{links.supportBot.username}
              </a>
              , если считаете это ошибкой. Можно проверить статус ещё раз.
            </p>
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void refresh()}
                disabled={refreshing}
              >
                {refreshing && <span className="spinner" />}
                {refreshing ? "Проверяем..." : "Проверить статус"}
              </button>
            </div>
          </>
        )}

        {error && (
          <div className="error-text" role="alert">
            {error}
          </div>
        )}

        <div
          style={{
            marginTop: 18,
            paddingTop: 14,
            borderTop: "1px solid var(--color-line)",
            display: "flex",
            flexWrap: "wrap",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 10,
            fontSize: 13,
          }}
        >
          <span className="muted">
            Вы вошли как {userName}
            {telegramVerified && ` · Telegram${maskedTelegram(me.user.telegram_id)}`}
            {me.user.email ? ` (${me.user.email})` : ""}
          </span>
          <div className="inline-actions" style={{ marginTop: 0 }}>
            <Link to="/app/settings" className="btn btn-ghost btn-small">
              Настройки и Telegram
            </Link>
            <button type="button" className="btn btn-ghost btn-small" onClick={onLogout}>
              Выйти
            </button>
          </div>
        </div>
      </div>
    </main>
  );
}
