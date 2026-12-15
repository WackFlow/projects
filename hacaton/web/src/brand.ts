export const BRAND_NAME = "EasyContur";

export const BRAND_TAGLINE = "Спокойный контур модерации чатов";

export const FALLBACK_BOT_USERNAMES = {
  config: "EasyContur_app",
  moderator: "EasyConturMod_bot",
  support: "EasyConturHelp_bot",
} as const;

export interface PublicConfigLike {
  brand_name?: string | null;
  moderator_bot_username?: string | null;
  config_bot_username?: string | null;
  support_bot_username?: string | null;
}

export interface BotLink {
  username: string;
  url: string;
}

export interface BrandLinks {
  brandName: string;
  configBot: BotLink;
  moderatorBot: BotLink;
  supportBot: BotLink;
}

export function telegramUrl(username: string): string {
  const clean = username
    .trim()
    .replace(/^https?:\/\/t\.me\//i, "")
    .replace(/^@/, "");
  return `https://t.me/${clean}`;
}

export function normalizeUsername(username: string): string {
  return username
    .trim()
    .replace(/^https?:\/\/t\.me\//i, "")
    .replace(/^@/, "");
}

function botLink(value: string | null | undefined, fallback: string): BotLink {
  const clean = value ? normalizeUsername(value) : "";
  const username = clean || fallback;
  return { username, url: telegramUrl(username) };
}

export function resolveBrandLinks(config?: PublicConfigLike | null): BrandLinks {
  return {
    brandName: config?.brand_name?.trim() || BRAND_NAME,
    configBot: botLink(config?.config_bot_username, FALLBACK_BOT_USERNAMES.config),
    moderatorBot: botLink(config?.moderator_bot_username, FALLBACK_BOT_USERNAMES.moderator),
    supportBot: botLink(config?.support_bot_username, FALLBACK_BOT_USERNAMES.support),
  };
}

export const FALLBACK_BRAND_LINKS: BrandLinks = resolveBrandLinks(null);
