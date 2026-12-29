import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { User } from "firebase/auth"
const mocks = vi.hoisted(() => ({ signOut: vi.fn(async () => undefined), auth: { currentUser: null as User | null } }))
vi.mock("firebase/auth", () => ({ signOut: mocks.signOut }))
vi.mock("@/lib/firebase", () => ({ getFirebaseAuth: () => mocks.auth }))
import { AuthSessionManager, IDLE_MS, sessionDeadline, type SessionMetadata } from "./authSession"

describe("browser login lifetime", () => {
  let manager: AuthSessionManager
  let user: User
  let updates: ReturnType<typeof vi.fn>
  let fetchMock: ReturnType<typeof vi.fn<(url: string, options: RequestInit) => Promise<Response>>>
  let cleanup: (() => void) | undefined
  let absolute: number
  let idle: number

  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date("2026-10-02T10:00:00Z"))
    vi.stubEnv("VITE_API_BASE_URL", "https://api.example")
    const values = new Map<string, string>()
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => values.set(key, value),
      removeItem: (key: string) => values.delete(key),
      clear: () => values.clear(),
    })
    localStorage.clear()
    mocks.signOut.mockClear()
    user = { uid: "u1", getIdToken: vi.fn(async () => "firebase-token"),
      getIdTokenResult: vi.fn(async () => ({ authTime: "Fri, 02 Oct 2026 10:00:00 GMT" })) } as unknown as User
    mocks.auth.currentUser = user
    updates = vi.fn()
    manager = new AuthSessionManager(updates)
    absolute = Date.now() / 1000 + 86400
    idle = Date.now() / 1000 + 3600
    fetchMock = vi.fn(async (_url: string, options: RequestInit) => {
      if (options.method === "DELETE") return new Response(null, { status: 204 })
      if (_url.endsWith("/activity")) idle = Math.min(Date.now() / 1000 + 3600, absolute)
      return new Response(JSON.stringify({ token: options.method === "POST" && _url.endsWith("/session") ? "device-token" : null,
        server_time: Date.now() / 1000, idle_expires_at: idle, absolute_expires_at: absolute }))
    })
    vi.stubGlobal("fetch", fetchMock)
  })

  afterEach(() => { cleanup?.(); cleanup = undefined; vi.useRealTimers(); vi.unstubAllGlobals(); vi.unstubAllEnvs() })

  it("signs out at one hour without background keepalive", async () => {
    await manager.start(user)
    await vi.advanceTimersByTimeAsync(IDLE_MS - 120_000)
    expect(updates.mock.lastCall?.[3]).toBe("idle")
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(120_000)
    expect(manager.session).toBeNull()
    expect(mocks.signOut).toHaveBeenCalledOnce()
  })

  it("records trusted activity after input dispatch and ignores a superseded login", async () => {
    await manager.start(user)
    const registered = vi.spyOn(window, "addEventListener")
    cleanup = manager.attach()
    const listener = registered.mock.calls.find(([name]) => name === "input")![1] as (event: Event) => void
    registered.mockRestore()
    const activity = vi.spyOn(manager, "recordActivity")
    listener({ isTrusted: true } as Event)
    expect(activity).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(0)
    expect(activity).toHaveBeenCalledOnce()
    listener({ isTrusted: false } as Event)
    await vi.advanceTimersByTimeAsync(0)
    expect(activity).toHaveBeenCalledOnce()
    listener({ isTrusted: true } as Event)
    manager.generation += 1
    await vi.advanceTimersByTimeAsync(0)
    expect(activity).toHaveBeenCalledOnce()
  })

  it("coalesces interactions and sends their trailing activity without extending through refresh", async () => {
    await manager.start(user)
    await vi.advanceTimersByTimeAsync(30_000)
    manager.recordActivity()
    await vi.advanceTimersByTimeAsync(15_000)
    manager.recordActivity()
    await vi.advanceTimersByTimeAsync(15_000)
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/activity"))).toHaveLength(1)
    const interaction = manager.session!.lastInteraction
    await vi.advanceTimersByTimeAsync(30_000)
    await manager.observe(user)
    expect(manager.session!.lastInteraction).toBe(interaction)
    await vi.advanceTimersByTimeAsync(IDLE_MS - 30_000)
    expect(manager.session).toBeNull()
  })

  it("activity cannot extend the daily deadline", async () => {
    absolute = Date.now() / 1000 + 90
    await manager.start(user)
    expect(updates.mock.lastCall?.[3]).toBe("absolute")
    await vi.advanceTimersByTimeAsync(60_000)
    manager.recordActivity()
    await vi.advanceTimersByTimeAsync(30_000)
    expect(manager.session).toBeNull()
    expect(updates.mock.calls.some(call => String(call[4]).includes("daily"))).toBe(true)
  })

  it("does not bootstrap restored Firebase credentials without an app session", async () => {
    await manager.observe(user)
    expect(fetchMock).not.toHaveBeenCalled()
    expect(mocks.signOut).toHaveBeenCalledOnce()
  })

  it("restores and validates existing metadata without counting page restoration as activity", async () => {
    await manager.start(user)
    const saved = manager.session!
    await vi.advanceTimersByTimeAsync(20_000)
    const restored = new AuthSessionManager(updates)
    await restored.observe(user)
    expect(restored.session?.lastInteraction).toBe(saved.lastInteraction)
    expect(fetchMock.mock.lastCall?.[1].method).toBe("GET")
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/session"))).toHaveLength(2)
  })

  it("shares activity and signout across tabs", async () => {
    await manager.start(user)
    cleanup = manager.attach()
    await vi.advanceTimersByTimeAsync(30_000)
    const saved = { ...manager.session!, lastInteraction: Date.now(), serverIdleDeadline: Date.now() + IDLE_MS }
    localStorage.setItem("chatbot.authSession.v1", JSON.stringify(saved))
    window.dispatchEvent(new StorageEvent("storage", { key: "chatbot.authSession.v1" }))
    expect(manager.session?.lastInteraction).toBe(saved.lastInteraction)
    localStorage.removeItem("chatbot.authSession.v1")
    window.dispatchEvent(new StorageEvent("storage", { key: "chatbot.authSession.v1" }))
    expect(manager.session).toBeNull()
  })

  it("coalesces activity across tabs even before a storage event is delivered", async () => {
    await manager.start(user)
    const second = new AuthSessionManager(updates)
    await second.observe(user)
    await vi.advanceTimersByTimeAsync(80_000)
    manager.recordActivity()
    await vi.advanceTimersByTimeAsync(0)
    second.recordActivity()
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/activity"))).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/activity"))).toHaveLength(2)
  })

  it("ignores expiry from a previous login generation", async () => {
    await manager.start(user)
    const old = manager.generation
    manager.beginAuthentication()
    await manager.start(user)
    manager.authenticating = false
    await manager.expire(old)
    expect(manager.session).not.toBeNull()
    expect(mocks.signOut).not.toHaveBeenCalled()
  })

  it("cannot restore authenticated content from validation that finishes after logout", async () => {
    await manager.start(user)
    let resolve: (response: Response) => void = () => undefined
    fetchMock.mockImplementationOnce(() => new Promise<Response>(done => { resolve = done }))
    const pending = manager.observe(user)
    await Promise.resolve(); await Promise.resolve()
    await manager.logout()
    resolve(new Response(JSON.stringify({ server_time: Date.now() / 1000,
      idle_expires_at: idle, absolute_expires_at: absolute })))
    await pending
    expect(manager.session).toBeNull()
    expect(updates.mock.lastCall?.[0]).toBeNull()
  })

  it("expires suspended/offline sessions on resume and detaches event listeners", async () => {
    await manager.start(user)
    cleanup = manager.attach()
    vi.setSystemTime(Date.now() + IDLE_MS)
    window.dispatchEvent(new Event("focus"))
    expect(manager.session).toBeNull()
    cleanup(); cleanup = undefined
    const observer = vi.spyOn(manager, "observe")
    window.dispatchEvent(new Event("focus"))
    expect(observer).not.toHaveBeenCalled()
  })

  it("enforces the earlier of local inactivity, server idle and daily expiry", () => {
    const session: SessionMetadata = { uid: "u", token: "t", authTime: 1,
      lastInteraction: 100, serverIdleDeadline: 200, absoluteDeadline: 300 }
    expect(sessionDeadline(session)).toBe(200)
  })
})
