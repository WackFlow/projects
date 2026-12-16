export type Lang = "ru" | "en";

const DICTIONARY: Record<Lang, Record<string, string>> = {
  ru: {
    overview: "Обзор",
    chats: "Чаты",
    incidents: "Инциденты",
    requests: "Заявки",
    audience: "Аудитория",
    analytics: "Аналитика",
    rules: "Правила и санкции",
    grids: "Сетки чатов",
    webhooks: "Вебхуки",
    llm: "LLM-судья",
    playground: "Playground",
    settings: "Настройки",
    logout: "Выйти",
    language: "Язык",
    menu: "Меню",
    onboarding: "Онбординг",
    usage: "Использование и квоты",
    trainer: "Тренажёр анти-фишинга",
  },
  en: {
    overview: "Overview",
    chats: "Chats",
    incidents: "Incidents",
    requests: "Requests",
    audience: "Audience",
    analytics: "Analytics",
    rules: "Rules and sanctions",
    grids: "Chat grids",
    webhooks: "Webhooks",
    llm: "LLM judge",
    playground: "Playground",
    settings: "Settings",
    logout: "Log out",
    language: "Language",
    menu: "Menu",
    onboarding: "Onboarding",
    usage: "Usage & Quotas",
    trainer: "Anti-phishing trainer",
  },
};

const LANG_KEY = "ec_lang";

export function getLang(): Lang {
  if (typeof localStorage === "undefined") return "ru";
  return localStorage.getItem(LANG_KEY) === "en" ? "en" : "ru";
}

export function setLang(lang: Lang): void {
  if (typeof localStorage !== "undefined") localStorage.setItem(LANG_KEY, lang);
}

export function translate(lang: Lang, key: string): string {
  return DICTIONARY[lang][key] ?? DICTIONARY.ru[key] ?? key;
}
