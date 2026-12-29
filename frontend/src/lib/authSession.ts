import { signOut, type User } from "firebase/auth"
import { getFirebaseAuth } from "@/lib/firebase"

export const IDLE_MS = 60 * 60 * 1000
export const WARNING_MS = 2 * 60 * 1000
const ACTIVITY_MS = 60 * 1000
const KEY = "chatbot.authSession.v1"
const AUTHENTICATING_KEY = `${KEY}.authentication`

export type SessionMetadata = {
  uid: string
  token: string
  authTime: number
  absoluteDeadline: number
  serverIdleDeadline: number
  lastInteraction: number
  lastActivitySent?: number
}
export type SessionWarning = "idle" | "absolute" | null
type SessionResponse = { token: string | null; server_time: number; idle_expires_at: number; absolute_expires_at: number }

export function sessionDeadline(session: SessionMetadata): number {
  return Math.min(session.absoluteDeadline, session.serverIdleDeadline, session.lastInteraction + IDLE_MS)
}

function readSession(): SessionMetadata | null {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(KEY) ?? "null")
    if (!raw || typeof raw !== "object") return null
    const value = raw as SessionMetadata
    if (typeof value.uid !== "string" || typeof value.token !== "string" || !value.token ||
        ![value.authTime, value.absoluteDeadline, value.serverIdleDeadline, value.lastInteraction].every(Number.isFinite) ||
        (value.lastActivitySent !== undefined && !Number.isFinite(value.lastActivitySent))) return null
    return value
  } catch { return null }
}

export class AuthSessionManager {
  session: SessionMetadata | null = null
  user: User | null = null
  generation = 0
  authenticating = false
  private expiryTimer: ReturnType<typeof setTimeout> | undefined
  private activityTimer: ReturnType<typeof setTimeout> | undefined
  private lastSent = 0
  private pendingActivity = false
  private activityInFlight = false
  private observerVersion = 0
  private disposed = false
  private authenticationTimer: ReturnType<typeof setTimeout> | undefined
  private authenticationId: string | undefined

  private readonly changed: (user: User | null, session: SessionMetadata | null, generation: number, warning: SessionWarning, message?: string) => void

  constructor(changed: AuthSessionManager["changed"]) { this.changed = changed }

  private publish(message?: string) {
    const session = this.session
    const deadline = session ? sessionDeadline(session) : Infinity
    const warning = session && deadline - Date.now() <= WARNING_MS
      ? (session.absoluteDeadline <= Math.min(session.serverIdleDeadline, session.lastInteraction + IDLE_MS) ? "absolute" : "idle") : null
    this.changed(this.user, session, this.generation, warning, message)
  }

  private persist() {
    try {
      if (this.session) {
        const shared = readSession()
        if (shared?.token === this.session.token && shared.uid === this.session.uid) {
          this.session = { ...this.session, lastInteraction: Math.max(this.session.lastInteraction, shared.lastInteraction),
            lastActivitySent: Math.max(this.session.lastActivitySent ?? 0, shared.lastActivitySent ?? 0) }
        }
        localStorage.setItem(KEY, JSON.stringify(this.session))
      }
      else localStorage.removeItem(KEY)
    } catch { /* The current tab still enforces expiry when storage is unavailable. */ }
  }

  private schedule() {
    clearTimeout(this.expiryTimer)
    if (!this.session || this.disposed) return
    const remaining = sessionDeadline(this.session) - Date.now()
    if (remaining <= 0) { void this.expire(this.generation); return }
    this.publish()
    this.expiryTimer = setTimeout(() => this.schedule(), remaining > WARNING_MS ? remaining - WARNING_MS : Math.min(remaining, 1000))
  }

  private apply(response: SessionResponse) {
    if (!this.session) return
    const offset = Date.now() - response.server_time * 1000
    this.session = { ...this.session, serverIdleDeadline: response.idle_expires_at * 1000 + offset,
      absoluteDeadline: response.absolute_expires_at * 1000 + offset }
    this.persist()
    this.schedule()
  }

  private async request(path: string, method: string, user: User, sessionToken?: string): Promise<SessionResponse> {
    const base = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "")
    if (!base) throw new Error("API is not configured")
    const token = await user.getIdToken()
    const response = await fetch(`${base}/auth/${path}`, { method, headers: {
      Authorization: `Bearer ${token}`, ...(sessionToken ? { "X-App-Session": sessionToken } : {}),
    }, signal: AbortSignal.timeout(15_000) })
    if (!response.ok) {
      if (response.status === 401) throw new Error("session_expired")
      throw new Error("Could not validate your login. Please try again.")
    }
    return response.status === 204 ? {} as SessionResponse : response.json() as Promise<SessionResponse>
  }

  beginAuthentication() {
    this.authenticating = true
    this.observerVersion++
    this.authenticationId = crypto.randomUUID()
    try { localStorage.setItem(AUTHENTICATING_KEY, JSON.stringify({ id: this.authenticationId, until: Date.now() + 30_000 })) } catch { /* The initiating tab still guards its login. */ }
    const previousUser = this.user
    const previousToken = this.session?.token
    if (previousUser && previousToken) void this.request("session", "DELETE", previousUser, previousToken).catch(() => undefined)
    this.clear(false)
    this.publish()
  }

  async start(user: User) {
    const generation = this.generation
    const result = await user.getIdTokenResult()
    const response = await this.request("session", "POST", user)
    if (generation !== this.generation || this.disposed) return
    if (!response.token) throw new Error("Could not establish your login")
    this.user = user
    this.session = { uid: user.uid, token: response.token, authTime: Date.parse(result.authTime) / 1000,
      lastInteraction: Date.now(), serverIdleDeadline: Infinity, absoluteDeadline: Infinity }
    this.lastSent = Date.now()
    this.session.lastActivitySent = this.lastSent
    this.apply(response)
    this.finishAuthentication()
  }

  private finishAuthentication() {
    try {
      const pending = JSON.parse(localStorage.getItem(AUTHENTICATING_KEY) ?? "null") as { id?: string } | null
      if (pending?.id === this.authenticationId) localStorage.removeItem(AUTHENTICATING_KEY)
    } catch { /* No cross-tab transition is available. */ }
    this.authenticationId = undefined
  }

  private waitForAuthentication(): boolean {
    let until = 0
    try { until = JSON.parse(localStorage.getItem(AUTHENTICATING_KEY) ?? "null")?.until ?? 0 } catch { return false }
    if (!Number.isFinite(until) || until <= Date.now()) return false
    // Another tab is replacing Firebase credentials. Hide old content and wait
    // for its new server session rather than signing out its in-progress login.
    if (this.session || this.user) { this.clear(false); this.publish() }
    clearTimeout(this.authenticationTimer)
    this.authenticationTimer = setTimeout(() => { void this.observe(getFirebaseAuth().currentUser) }, Math.min(until - Date.now(), 30_000))
    return true
  }

  async observe(user: User | null) {
    if (this.authenticating || this.disposed) return
    if (this.waitForAuthentication()) return
    clearTimeout(this.authenticationTimer)
    const version = ++this.observerVersion
    if (!user) { this.clear(); this.publish(); return }
    const stored = this.session ?? readSession()
    if (!stored || stored.uid !== user.uid || sessionDeadline(stored) <= Date.now()) {
      await this.expire(this.generation, "Please sign in again to establish a secure session.")
      return
    }
    try {
      const result = await user.getIdTokenResult()
      if (version !== this.observerVersion || this.authenticating || this.disposed) return
      if (Date.parse(result.authTime) / 1000 !== stored.authTime) throw new Error("session_expired")
      const response = await this.request("session", "GET", user, stored.token)
      if (version !== this.observerVersion || this.authenticating || this.disposed) return
      if (this.session && this.session.token !== stored.token) { this.clear(false); this.publish() }
      this.user = user
      this.session = stored
      this.apply(response)
    } catch (error) {
      if (version !== this.observerVersion || this.authenticating || this.disposed) return
      await this.expire(this.generation, error instanceof Error && error.message !== "session_expired"
        ? error.message : undefined)
    }
  }

  recordActivity = () => {
    if (!this.session || document.visibilityState !== "visible") return
    if (sessionDeadline(this.session) <= Date.now()) { void this.expire(this.generation); return }
    this.session = { ...this.session, lastInteraction: Date.now() }
    this.pendingActivity = true
    this.persist()
    this.schedule()
    const delay = Math.max(0, ACTIVITY_MS - (Date.now() - Math.max(this.lastSent, this.session.lastActivitySent ?? 0)))
    if (this.activityTimer === undefined) {
      this.activityTimer = setTimeout(() => { this.activityTimer = undefined; void this.flushActivity() }, delay)
    }
  }

  private async flushActivity() {
    if (navigator.locks) {
      await navigator.locks.request("chatbot-auth-activity", () => this.sendActivity())
    } else await this.sendActivity()
  }

  private async sendActivity() {
    if (!this.pendingActivity || !this.session || !this.user || this.activityInFlight) return
    const shared = readSession()
    const lastSent = Math.max(this.lastSent, this.session.lastActivitySent ?? 0,
      shared?.token === this.session.token ? shared.lastActivitySent ?? 0 : 0)
    if (Date.now() - lastSent < ACTIVITY_MS) {
      this.activityTimer = setTimeout(() => { this.activityTimer = undefined; void this.flushActivity() }, ACTIVITY_MS - (Date.now() - lastSent))
      return
    }
    const generation = this.generation
    const session = this.session
    const interaction = session.lastInteraction
    this.pendingActivity = false
    this.activityInFlight = true
    this.lastSent = Date.now()
    this.session = { ...this.session, lastActivitySent: this.lastSent }
    this.persist()
    try {
      const response = await this.request("activity", "POST", this.user, session.token)
      if (generation === this.generation && this.session?.token === session.token) this.apply(response)
    } catch (error) {
      if (generation === this.generation && error instanceof Error && error.message === "session_expired") await this.expire(generation)
    } finally {
      this.activityInFlight = false
      if (generation === this.generation && this.session && this.session.lastInteraction > interaction) {
        this.pendingActivity = true
        if (this.activityTimer === undefined) this.activityTimer = setTimeout(() => {
          this.activityTimer = undefined; void this.flushActivity()
        }, Math.max(0, ACTIVITY_MS - (Date.now() - this.lastSent)))
      }
    }
  }

  private clear(persist = true) {
    this.observerVersion++
    clearTimeout(this.expiryTimer)
    clearTimeout(this.activityTimer)
    this.activityTimer = undefined
    this.pendingActivity = false
    this.generation++
    this.session = null
    this.user = null
    if (persist) this.persist()
  }

  async expire(generation: number, message?: string) {
    if (generation !== this.generation) return
    const daily = this.session && Date.now() >= this.session.absoluteDeadline
    this.clear()
    this.publish(message ?? (daily ? "Your daily session expired. Please sign in again." : "Your session expired after inactivity. Please sign in again."))
    try { await signOut(getFirebaseAuth()) } catch { /* Server expiry remains authoritative. */ }
  }

  async logout() {
    const user = this.user
    const token = this.session?.token
    this.finishAuthentication()
    this.clear()
    this.publish()
    const revoke = user && token ? this.request("session", "DELETE", user, token).catch(() => undefined) : Promise.resolve()
    try { await signOut(getFirebaseAuth()) } finally { await revoke }
  }

  valid(): boolean {
    if (!this.session || sessionDeadline(this.session) <= Date.now()) {
      void this.expire(this.generation)
      return false
    }
    return true
  }

  attach(): () => void {
    this.disposed = false
    let interactionDispatch: ReturnType<typeof setTimeout> | undefined
    const interact = (event: Event) => {
      if (!event.isTrusted || interactionDispatch !== undefined) return
      const generation = this.generation
      // Let React's input/change handler accept the new value before activity
      // publishes auth state. Publishing in capture can restore the old value
      // of a controlled input before its own handler receives the event.
      // Browser microtask checkpoints can run between native listeners, so
      // use the next task rather than a microtask for this dispatch boundary.
      interactionDispatch = setTimeout(() => {
        interactionDispatch = undefined
        if (!this.disposed && generation === this.generation) this.recordActivity()
      }, 0)
    }
    // Scroll events also come from automatic chat scrolling. Wheel, keyboard,
    // pointer and touch events cover intentional scrolling without counting it.
    const events = ["keydown", "pointerdown", "pointermove", "wheel", "touchstart", "input"]
    events.forEach(event => window.addEventListener(event, interact, { passive: true, capture: true }))
    const resume = () => {
      if (document.visibilityState === "visible") {
        this.schedule()
        if (this.session && this.user) void this.observe(this.user)
      }
    }
    const storage = (event: StorageEvent) => {
      if (event.key === AUTHENTICATING_KEY) {
        if (!this.authenticating) void this.observe(getFirebaseAuth().currentUser)
        return
      }
      if (event.key !== KEY) return
      if (this.waitForAuthentication()) return
      const stored = readSession()
      if (!stored) { void this.expire(this.generation, "You signed out in another tab."); return }
      if (this.user?.uid === stored.uid && this.session?.token === stored.token) {
        this.session = { ...stored, lastInteraction: Math.max(stored.lastInteraction, this.session.lastInteraction) }
        this.schedule()
      } else if (getFirebaseAuth().currentUser) {
        this.clear(false)
        this.publish()
        this.session = stored
        void this.observe(getFirebaseAuth().currentUser)
      }
    }
    window.addEventListener("focus", resume)
    window.addEventListener("online", resume)
    document.addEventListener("visibilitychange", resume)
    window.addEventListener("storage", storage)
    this.schedule()
    return () => {
      if (interactionDispatch !== undefined) clearTimeout(interactionDispatch)
      this.disposed = true
      this.observerVersion++
      clearTimeout(this.expiryTimer)
      clearTimeout(this.activityTimer)
      clearTimeout(this.authenticationTimer)
      this.activityTimer = undefined
      events.forEach(event => window.removeEventListener(event, interact, true))
      window.removeEventListener("focus", resume)
      window.removeEventListener("online", resume)
      document.removeEventListener("visibilitychange", resume)
      window.removeEventListener("storage", storage)
    }
  }
}
