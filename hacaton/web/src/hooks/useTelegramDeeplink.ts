import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, pollTelegramDeeplink, startTelegramDeeplink } from "../api";
import type { TelegramDeeplinkStatusResponse } from "../api-types";

export type DeeplinkPhase = "idle" | "starting" | "waiting" | "confirmed" | "expired" | "error";

interface UseTelegramDeeplinkOptions {
  purpose: "login" | "link";
  skipAuth: boolean;
  onConfirmed: (data: TelegramDeeplinkStatusResponse) => void;
}

export interface TelegramDeeplinkState {
  phase: DeeplinkPhase;
  error: string;
  deepLink: string;
  secondsLeft: number;
  starting: boolean;
  start: () => Promise<void>;
  reset: () => void;
}

const POLL_INTERVAL_MS = 1500;
const MAX_WAIT_SECONDS = 300;

function expiryMessage(status: string): string {
  if (status === "consumed") return "Эта ссылка уже использована. Запустите вход заново.";
  if (status === "invalid") return "Ссылка недействительна. Запустите вход заново.";
  return "Время ожидания истекло. Запустите вход заново.";
}

export function formatSeconds(total: number): string {
  const safe = Math.max(0, Math.floor(total));
  const minutes = Math.floor(safe / 60);
  const seconds = safe % 60;
  return `${minutes}:${seconds.toString().padStart(2, "0")}`;
}

export function useTelegramDeeplink({
  purpose,
  skipAuth,
  onConfirmed,
}: UseTelegramDeeplinkOptions): TelegramDeeplinkState {
  const [phase, setPhase] = useState<DeeplinkPhase>("idle");
  const [error, setError] = useState("");
  const [deepLink, setDeepLink] = useState("");
  const [secondsLeft, setSecondsLeft] = useState(0);
  const [pollToken, setPollToken] = useState<string | null>(null);
  const deadlineRef = useRef(0);
  const onConfirmedRef = useRef(onConfirmed);
  onConfirmedRef.current = onConfirmed;

  useEffect(() => {
    if (!pollToken) return;
    let cancelled = false;
    let inFlight = false;

    const expire = (message: string) => {
      cancelled = true;
      setPollToken(null);
      setPhase("expired");
      setError(message);
    };

    const poll = async () => {
      if (cancelled || inFlight) return;
      if (Date.now() >= deadlineRef.current) {
        expire("Время ожидания истекло. Запустите вход заново.");
        return;
      }
      inFlight = true;
      try {
        const data = await pollTelegramDeeplink(pollToken, skipAuth);
        if (cancelled) return;
        const status = (data.status || "").toLowerCase();
        if (status === "confirmed") {
          cancelled = true;
          setPollToken(null);
          setPhase("confirmed");
          onConfirmedRef.current(data);
          return;
        }
        if (status === "expired" || status === "consumed" || status === "invalid") {
          expire(expiryMessage(status));
          return;
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 404) {
          expire("Ссылка недействительна или истекла. Запустите вход заново.");
          return;
        }
        cancelled = true;
        setPollToken(null);
        setPhase("error");
        setError(err instanceof Error ? err.message : "Не удалось проверить статус подтверждения");
      } finally {
        inFlight = false;
      }
    };

    void poll();
    const pollTimer = window.setInterval(() => {
      void poll();
    }, POLL_INTERVAL_MS);
    const tickTimer = window.setInterval(() => {
      if (cancelled) return;
      const left = Math.max(0, Math.ceil((deadlineRef.current - Date.now()) / 1000));
      setSecondsLeft(left);
      if (left <= 0) {
        expire("Время ожидания истекло. Запустите вход заново.");
      }
    }, 1000);

    return () => {
      cancelled = true;
      window.clearInterval(pollTimer);
      window.clearInterval(tickTimer);
    };
  }, [pollToken, skipAuth]);

  const start = useCallback(async () => {
    setPhase("starting");
    setError("");
    setDeepLink("");
    setSecondsLeft(0);
    setPollToken(null);
    try {
      const data = await startTelegramDeeplink(purpose, skipAuth);
      if (!data.deep_link || !data.token) {
        setPhase("error");
        setError("Сервер не вернул ссылку для входа через Telegram");
        return;
      }
      const ttlRaw = data.expires_in && data.expires_in > 0 ? data.expires_in : MAX_WAIT_SECONDS;
      const ttl = Math.min(ttlRaw, MAX_WAIT_SECONDS);
      deadlineRef.current = Date.now() + ttl * 1000;
      setSecondsLeft(ttl);
      setDeepLink(data.deep_link);
      setPhase("waiting");
      setPollToken(data.token);
    } catch (err) {
      setPhase("error");
      setError(err instanceof Error ? err.message : "Не удалось запустить вход через Telegram");
    }
  }, [purpose, skipAuth]);

  const reset = useCallback(() => {
    deadlineRef.current = 0;
    setPollToken(null);
    setPhase("idle");
    setError("");
    setDeepLink("");
    setSecondsLeft(0);
  }, []);

  return {
    phase,
    error,
    deepLink,
    secondsLeft,
    starting: phase === "starting",
    start,
    reset,
  };
}
