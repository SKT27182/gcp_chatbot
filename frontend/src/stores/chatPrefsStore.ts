import { create } from "zustand"
import { persist } from "zustand/middleware"

type ChatPrefsState = {
  sidebarOpen: boolean
  selectedModel: string | null
  setSidebarOpen: (open: boolean) => void
  setSelectedModel: (model: string) => void
}

export const useChatPrefsStore = create<ChatPrefsState>()(
  persist(
    (set) => ({
      sidebarOpen: true,
      selectedModel: null,
      setSidebarOpen: (sidebarOpen) => set({ sidebarOpen }),
      setSelectedModel: (selectedModel) => set({ selectedModel }),
    }),
    {
      name: "gcp-chatbot-prefs",
      partialize: (state) => ({
        sidebarOpen: state.sidebarOpen,
        selectedModel: state.selectedModel,
      }),
    },
  ),
)
