import { create } from "zustand"
import type { ChatMessage, SessionSummary } from "@/lib/api"

type ChatState = {
  sessionId: string | null
  messages: ChatMessage[]
  draft: string
  sessions: SessionSummary[]
  setDraft: (value: string) => void
  setSessionId: (sessionId: string | null) => void
  setMessages: (messages: ChatMessage[]) => void
  addMessage: (message: ChatMessage) => void
  appendToLastAssistant: (chunk: string) => void
  replaceLastAssistant: (patch: Partial<ChatMessage> & { content: string }) => void
  removeLastEmptyAssistant: () => void
  setSessions: (sessions: SessionSummary[]) => void
  upsertSession: (session: SessionSummary) => void
  removeSession: (sessionId: string) => void
  patchSession: (sessionId: string, patch: Partial<SessionSummary>) => void
  resetConversation: () => void
  clearUserState: () => void
  loadConversation: (sessionId: string, messages: ChatMessage[]) => void
}

const TITLE_MAX_LEN = 60

function titleFromMessage(message: string): string {
  const cleaned = message.trim().replace(/\s+/g, " ")
  if (cleaned.length <= TITLE_MAX_LEN) return cleaned || "New chat"
  return `${cleaned.slice(0, TITLE_MAX_LEN - 1)}…`
}

if (typeof localStorage !== "undefined") {
  localStorage.removeItem("gcp-chatbot-session")
}

export const useChatStore = create<ChatState>()((set) => ({
  sessionId: null,
  messages: [],
  draft: "",
  sessions: [],
  setDraft: (draft) => set({ draft }),
  setSessionId: (sessionId) => set({ sessionId }),
  setMessages: (messages) => set({ messages }),
  addMessage: (message) =>
    set((state) => ({
      messages: [...state.messages, message],
    })),
  appendToLastAssistant: (chunk) =>
    set((state) => {
      const messages = [...state.messages]
      const last = messages[messages.length - 1]
      if (!last || last.role !== "assistant") {
        messages.push({ role: "assistant", content: chunk, status: "streaming" })
      } else {
        messages[messages.length - 1] = {
          ...last,
          content: last.content + chunk,
          status: "streaming",
        }
      }
      return { messages }
    }),
  replaceLastAssistant: (patch) =>
    set((state) => {
      const messages = [...state.messages]
      const last = messages[messages.length - 1]
      if (!last || last.role !== "assistant") return state
      messages[messages.length - 1] = { ...last, ...patch }
      return { messages }
    }),
  removeLastEmptyAssistant: () =>
    set((state) => {
      const last = state.messages[state.messages.length - 1]
      if (!last || last.role !== "assistant" || last.content) return state
      return { messages: state.messages.slice(0, -1) }
    }),
  setSessions: (sessions) => set({ sessions }),
  upsertSession: (session) =>
    set((state) => {
      const existing = state.sessions.find((s) => s.session_id === session.session_id)
      const merged: SessionSummary = {
        ...session,
        title: existing?.title || session.title,
        title_source: existing?.title_source || session.title_source,
      }
      const rest = state.sessions.filter((s) => s.session_id !== session.session_id)
      return {
        sessions: [merged, ...rest].sort((a, b) => {
          const at = a.updated_at ? Date.parse(a.updated_at) : 0
          const bt = b.updated_at ? Date.parse(b.updated_at) : 0
          return bt - at
        }),
      }
    }),
  removeSession: (sessionId) =>
    set((state) => ({
      sessions: state.sessions.filter((s) => s.session_id !== sessionId),
      ...(state.sessionId === sessionId ? { sessionId: null, messages: [], draft: "" } : {}),
    })),
  patchSession: (sessionId, patch) =>
    set((state) => ({
      sessions: state.sessions.map((s) => (s.session_id === sessionId ? { ...s, ...patch } : s)),
    })),
  resetConversation: () =>
    set({
      sessionId: null,
      messages: [],
      draft: "",
    }),
  clearUserState: () =>
    set({
      sessionId: null,
      messages: [],
      draft: "",
      sessions: [],
    }),
  loadConversation: (sessionId, messages) =>
    set({
      sessionId,
      messages,
      draft: "",
    }),
}))

export function buildLocalSessionSummary(
  sessionId: string,
  userMessage: string,
  assistantReply: string,
): SessionSummary {
  return {
    session_id: sessionId,
    title: titleFromMessage(userMessage),
    preview: titleFromMessage(assistantReply),
    updated_at: new Date().toISOString(),
    title_source: "fallback",
  }
}

export { titleFromMessage }
