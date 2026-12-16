import type { MeData, PanelChat } from "./panel-types";

export function fullAccess(me: MeData) {
  return (
    (me.role === "owner" && me.full_access !== false) ||
    (me.role === "chat_moderator" && me.full_access === true && me.panel_rank === 5)
  );
}

export function scopedModerator(me: MeData) {
  return me.role === "chat_moderator" && !fullAccess(me);
}

export function chatRank(me: MeData, chat: PanelChat) {
  if (fullAccess(me)) return 5;
  if (!scopedModerator(me)) return 0;
  // The organization rank is a ceiling, never authority for a specific chat.
  const rank = chat.panel_rank ?? 0;
  return chat.platform === "telegram" &&
    chat.status === "active" &&
    Number.isInteger(rank) &&
    rank >= 1 &&
    rank <= 4 &&
    rank <= (me.panel_rank ?? 0)
    ? rank
    : 0;
}

export function sectionAllowed(me: MeData, path: string) {
  if (path === "/app/superadmin") return !!me.user.is_superadmin;
  if (path === "/app/llm")
    return fullAccess(me) && me.org?.status === "approved" && !me.org.is_demo;
  if (!scopedModerator(me)) return true;
  if (path === "/app/rules") return me.panel_rank === 3 || me.panel_rank === 4;
  return ["/app/chats", "/app/incidents", "/app/settings"].includes(path);
}
