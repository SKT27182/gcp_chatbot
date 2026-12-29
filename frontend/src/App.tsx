import { QueryClientProvider } from "@tanstack/react-query"
import { useEffect } from "react"
import { ChatPage } from "@/features/chat/ChatPage"
import { queryClient } from "@/lib/queryClient"
import { useAuthStore } from "@/stores/authStore"
import { useThemeStore } from "@/stores/themeStore"

function ThemeBoot() {
  const theme = useThemeStore((s) => s.theme)
  const colorScheme = useThemeStore((s) => s.colorScheme)
  const customColor = useThemeStore((s) => s.customColor)
  const customBgColor = useThemeStore((s) => s.customBgColor)

  useEffect(() => {
    const root = document.documentElement
    if (theme === "dark") {
      root.classList.add("dark")
      if (customBgColor) {
        root.style.setProperty("--color-background", customBgColor)
      } else {
        root.style.removeProperty("--color-background")
      }
    } else {
      root.classList.remove("dark")
      // Ensure all inline dark overrides are removed in Light mode
      root.style.removeProperty("--color-background")
      root.style.removeProperty("--color-card")
      root.style.removeProperty("--color-sidebar")
      root.style.removeProperty("--color-muted")
      root.style.removeProperty("--color-border")
      root.style.removeProperty("--color-foreground")
      root.style.removeProperty("--color-card-foreground")
      root.style.removeProperty("--color-sidebar-foreground")
      root.style.removeProperty("--color-muted-foreground")
    }
    root.style.colorScheme = theme

    if (customColor) {
      root.setAttribute("data-color-scheme", "custom")
      root.style.setProperty("--color-primary", customColor)
      root.style.setProperty("--color-ring", customColor)
      root.style.setProperty("--color-accent-glow", customColor)
    } else {
      root.setAttribute("data-color-scheme", colorScheme)
    }
  }, [theme, colorScheme, customColor, customBgColor])
  return null
}

function SessionExpiryWarning() {
  const warning = useAuthStore(s => s.sessionWarning)
  const user = useAuthStore(s => s.user)
  const recordActivity = useAuthStore(s => s.recordActivity)
  const logout = useAuthStore(s => s.logout)
  if (!user || !warning) return null
  return (
    <div role="alert" className="fixed bottom-4 left-1/2 z-50 w-[min(90vw,420px)] -translate-x-1/2 rounded-xl border border-border bg-card p-4 shadow-xl">
      <p className="text-sm text-foreground">{warning === "idle" ? "Your session will expire soon because of inactivity." : "Your daily session will expire soon. Please sign in again."}</p>
      <button className="mt-3 rounded-lg bg-primary px-4 py-2 text-sm text-primary-foreground" onClick={warning === "idle" ? recordActivity : () => void logout()}>
        {warning === "idle" ? "Stay signed in" : "Sign in again"}
      </button>
    </div>
  )
}

function AuthBoot() {
  const init = useAuthStore((s) => s.init)
  useEffect(() => init(), [init])
  return null
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeBoot />
      <AuthBoot />
      <SessionExpiryWarning />
      <main className="h-full">
        <ChatPage />
      </main>
    </QueryClientProvider>
  )
}
