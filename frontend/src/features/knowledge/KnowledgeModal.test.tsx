import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { RagSettings } from "@/lib/api"
import { ragSettingsQueryKey } from "@/lib/queryKeys"
import { KnowledgeModal } from "./KnowledgeModal"

const mocks = vi.hoisted(() => ({
  owner: { user: { uid: "u1" }, sessionGeneration: 1 },
  get: vi.fn(), put: vi.fn(),
}))
vi.mock("@/stores/authStore", () => ({ useAuthStore: Object.assign(
  (selector: (state: typeof mocks.owner) => unknown) => selector(mocks.owner),
  { getState: () => mocks.owner },
) }))
vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  getRagSettings: mocks.get,
  putRagSettings: mocks.put,
  listRagBackends: async () => ({ backends: [{ id: "firestore", label: "Firestore", available: true }], default: "firestore" }),
}))

const initial: RagSettings = { enabled: true, default_backend: "firestore", chunking_revision: 0,
  rebuild_pending: false, chunking: { strategy: "recursive", chunk_size: 512, chunk_overlap: 50 } }

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<QueryClientProvider client={client}><KnowledgeModal open onClose={() => {}}
    documents={[]} uploadPercents={{}} onFiles={() => {}} uploading={false} error={null} /></QueryClientProvider>)
  fireEvent.click(screen.getByRole("button", { name: "Chunking settings" }))
  return client
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.owner.user = { uid: "u1" }
  mocks.owner.sessionGeneration = 1
  mocks.get.mockResolvedValue(initial)
  mocks.put.mockImplementation(async update => {
    const saved = { ...initial, ...update, chunking_revision: 1, rebuild_pending: true }
    mocks.get.mockResolvedValue(saved)
    return saved
  })
})
afterEach(() => cleanup())

describe("library chunking settings", () => {
  it("loads defaults and saves one global strategy with editable size and overlap", async () => {
    const client = mount()
    await waitFor(() => expect(client.getQueryData(ragSettingsQueryKey("u1"))).toEqual(initial))
    expect((screen.getByLabelText("Chunk size") as HTMLInputElement).value).toBe("512")
    expect((screen.getByLabelText("Chunk overlap") as HTMLInputElement).value).toBe("50")
    expect(screen.getAllByRole("option").filter(option => ["recursive", "fixed", "paragraph", "sentence", "semantic"].includes((option as HTMLOptionElement).value))).toHaveLength(5)
    fireEvent.change(screen.getByLabelText("Chunking strategy"), { target: { value: "semantic" } })
    fireEvent.change(screen.getByLabelText("Chunk size"), { target: { value: "256" } })
    fireEvent.change(screen.getByLabelText("Chunk overlap"), { target: { value: "25" } })
    await waitFor(() => expect((screen.getByRole("button", { name: "Save and rebuild library" }) as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByRole("button", { name: "Save and rebuild library" }))
    await waitFor(() => expect(mocks.put).toHaveBeenCalledWith({ chunking: { strategy: "semantic", chunk_size: 256, chunk_overlap: 25 } }, expect.anything()))
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Library rebuild in progress"))
  })

  it("rejects invalid overlap and size before sending the update", async () => {
    const client = mount()
    await waitFor(() => expect(client.getQueryData(ragSettingsQueryKey("u1"))).toEqual(initial))
    fireEvent.change(screen.getByLabelText("Chunk overlap"), { target: { value: "512" } })
    expect(screen.getByRole("alert").textContent).toContain("smaller than size")
    expect((screen.getByRole("button", { name: "Save and rebuild library" }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(screen.getByLabelText("Chunk overlap"), { target: { value: "0" } })
    fireEvent.change(screen.getByLabelText("Chunk size"), { target: { value: "4097" } })
    expect((screen.getByRole("button", { name: "Save and rebuild library" }) as HTMLButtonElement).disabled).toBe(true)
    expect(mocks.put).not.toHaveBeenCalled()
  })

  it("ignores a save response from a previous app session", async () => {
    let finish!: (value: RagSettings) => void
    mocks.put.mockImplementation(() => new Promise<RagSettings>(resolve => { finish = resolve }))
    const client = mount()
    await waitFor(() => expect(client.getQueryData(ragSettingsQueryKey("u1"))).toEqual(initial))
    fireEvent.change(screen.getByLabelText("Chunk size"), { target: { value: "256" } })
    fireEvent.click(screen.getByRole("button", { name: "Save and rebuild library" }))
    await waitFor(() => expect(mocks.put).toHaveBeenCalledOnce())
    const newer = { ...initial, chunking: { ...initial.chunking, chunk_size: 1024 } }
    mocks.owner.sessionGeneration += 1
    act(() => client.setQueryData(ragSettingsQueryKey("u1"), newer))
    await act(async () => { finish({ ...initial, chunking_revision: 99 }); await Promise.resolve() })
    expect(client.getQueryData(ragSettingsQueryKey("u1"))).toEqual(newer)
  })

  it("keeps unsaved numeric edits when refreshed settings arrive", async () => {
    const client = mount()
    await waitFor(() => expect(client.getQueryData(ragSettingsQueryKey("u1"))).toEqual(initial))
    fireEvent.change(screen.getByLabelText("Chunk size"), { target: { value: "384" } })
    fireEvent.change(screen.getByLabelText("Chunk overlap"), { target: { value: "30" } })
    act(() => client.setQueryData(ragSettingsQueryKey("u1"), { ...initial,
      chunking: { strategy: "sentence", chunk_size: 256, chunk_overlap: 25 } }))
    expect((screen.getByLabelText("Chunk size") as HTMLInputElement).value).toBe("384")
    expect((screen.getByLabelText("Chunk overlap") as HTMLInputElement).value).toBe("30")
  })
})
