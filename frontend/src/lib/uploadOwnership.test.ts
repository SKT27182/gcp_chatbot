import { beforeEach, describe, expect, it, vi } from "vitest"
const mocks = vi.hoisted(() => ({ getIdToken: vi.fn(async () => "firebase"), state: {
  user: { uid: "u1" }, sessionToken: "session", sessionGeneration: 1, expireSession: vi.fn(), getIdToken: () => Promise.resolve("firebase"),
} }))
vi.mock("@/stores/authStore", () => ({ useAuthStore: { getState: () => mocks.state } }))
import { uploadDocument } from "./api"

describe("duplicate upload ownership", () => {
  beforeEach(() => {
    vi.stubEnv("VITE_API_BASE_URL", "https://api.example")
    // api.ts reads the environment at import; test config supplies it before collection.
    vi.stubGlobal("crypto", { subtle: { digest: vi.fn(async () => new Uint8Array(32).buffer) } })
  })
  it("does not register cleanup ownership when lookup of an existing document fails", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ document_id: "existing", already_indexed: true })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "unavailable" }), { status: 503 }))
    vi.stubGlobal("fetch", fetchMock)
    const onStarted = vi.fn()
    const file = new File(["same content"], "file.txt", { type: "text/plain" })
    file.arrayBuffer = async () => new ArrayBuffer(1)
    await expect(uploadDocument(file, "firestore", { onStarted })).rejects.toThrow("unavailable")
    expect(onStarted).not.toHaveBeenCalled()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls.every(([, init]) => init.method !== "DELETE")).toBe(true)
  })
})
