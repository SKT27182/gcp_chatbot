import { useAuthStore } from "@/stores/authStore"

export type ChatMessage = {
  message_id?: string | null
  /** Stable client-side rendering identity. */
  clientId?: string
  role: "user" | "assistant"
  content: string
  /** Client-only; never written to Firestore. */
  status?: "streaming" | "done" | "error" | "cancelled"
  citations?: Citation[]
}

export type ChatResponse = {
  session_id: string
  reply: string
}

export type TitleSource = "fallback" | "llm"

export type SessionSummary = {
  session_id: string
  title: string
  preview: string
  updated_at: string | null
  title_source?: TitleSource | null
}

export type SessionHistoryResponse = {
  session_id: string
  messages: ChatMessage[]
  rag_document_ids: string[]
}

export type StreamChatHandlers = {
  onSession?: (sessionId: string) => void
  onToken?: (content: string) => void
  onDone?: (sessionId: string, citations?: Citation[], documentsUsed?: boolean) => void
  onError?: (detail: string, code?: string) => void
  signal?: AbortSignal
}

export type RagOptions = {
  enabled?: boolean
  backend?: VectorBackend | null
  document_ids?: string[] | null
}

export type VectorBackend = "firestore" | "vertex"

export type Citation = {
  source_number: number
  document_id: string
  filename: string
  chunk_id: string
  ordinal: number
  kind: "text" | "table" | "figure"
  snippet: string
  page?: number | null
  image_path?: string | null
  image_url?: string | null
  score?: number | null
}

export type RagBackendInfo = {
  id: VectorBackend
  label: string
  default: boolean
  available: boolean
}

export type RagBackendListResponse = {
  backends: RagBackendInfo[]
  default: VectorBackend
}

export type ChunkingStrategy = "fixed" | "recursive" | "paragraph" | "sentence" | "semantic"

export type ChunkingSettings = {
  strategy: ChunkingStrategy
  chunk_size: number
  chunk_overlap: number
}

export type RagSettings = {
  chunking: ChunkingSettings
  chunking_revision: number
  rebuild_pending: boolean
  enabled: boolean
  default_backend: VectorBackend
}

export type DocumentStatus =
  | "uploading"
  | "queued"
  | "processing"
  | "ready"
  | "failed"
  | "deleting"
  | "delete_failed"

export type DocumentStage =
  | "chunking"
  | "uploading"
  | "queued"
  | "parsing"
  | "embedding"
  | "indexing"
  | "ready"
  | "failed"
  | "deleting"
  | "delete_failed"

export function isDocumentTerminal(status: DocumentStatus): boolean {
  return status === "ready" || status === "failed" || status === "delete_failed"
}

export function isDocumentRetrievable(document: DocumentRecord): boolean {
  return (
    (document.status === "ready" && !document.operation_id) ||
    (document.operation_type === "reindex_document" &&
      document.chunk_count > 0 &&
      document.status === "processing")
  )
}

export type DocumentRecord = {
  document_id: string
  user_id: string
  filename: string
  mime_type: string
  size_bytes: number
  checksum_sha256: string
  status: DocumentStatus
  stage: DocumentStage
  progress: number
  progress_current: number | null
  progress_total: number | null
  vector_backend: VectorBackend
  chunk_count: number
  failure_retryable?: boolean
  failed_operation_type?: "ingest_document" | "reindex_document" | null
  cleanup_pending?: boolean
  generation?: number
  parse_cache_version?: number
  chunking_revision?: number | null
  pending_generation?: number | null
  pending_vector_backend?: VectorBackend | null
  operation_id?: string | null
  operation_type?: "ingest_document" | "delete_document" | "reindex_document" | null
  reindex_error_code?: string | null
  truncated?: boolean
  source_page_count?: number | null
  indexed_page_count?: number | null
  truncation_reason?: string | null
  error_code: string | null
  source_uri: string
  created_at: string
  updated_at: string
}

export type DocumentFileResponse = {
  url: string
  expires_in_seconds: number
  filename: string
  mime_type: string
}

export const MAX_RAG_DOCUMENTS = 30

export type ModelInfo = {
  id: string
  family: string
  label: string
  location: string
}

export type ModelListResponse = {
  models: ModelInfo[]
  default: string
}

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(
  /\/$/,
  "",
)

if (!API_BASE_URL) {
  console.warn("VITE_API_BASE_URL is not set; chat requests will fail.")
}

export function getApiBaseUrl(): string {
  if (!API_BASE_URL) {
    throw new Error("VITE_API_BASE_URL is not configured")
  }
  return API_BASE_URL
}

async function authHeaders(extra?: HeadersInit): Promise<HeadersInit> {
  const generation = useAuthStore.getState().sessionGeneration
  const token = await useAuthStore.getState().getIdToken()
  if (generation !== useAuthStore.getState().sessionGeneration || !token || !useAuthStore.getState().sessionToken) throw new DOMException("Login changed", "AbortError")
  const headers: Record<string, string> = {
    ...(extra as Record<string, string> | undefined),
  }
  if (token) {
    headers.Authorization = `Bearer ${token}`
    headers["X-App-Session"] = useAuthStore.getState().sessionToken!
  }
  return headers
}

const responseSessions = new WeakMap<Response, { token: string; generation: number }>()

function assertResponseSession(response: Response) {
  const captured = responseSessions.get(response)
  if (captured && (captured.token !== useAuthStore.getState().sessionToken || captured.generation !== useAuthStore.getState().sessionGeneration)) {
    throw new DOMException("Login changed", "AbortError")
  }
}

async function apiJson<T>(response: Response): Promise<T> {
  const value = await response.json() as T
  assertResponseSession(response)
  return value
}

async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const token = new Headers(init?.headers).get("X-App-Session")
  const generation = useAuthStore.getState().sessionGeneration
  if (token && token !== useAuthStore.getState().sessionToken) throw new DOMException("Login changed", "AbortError")
  const response = await fetch(input, init)
  if (token) responseSessions.set(response, { token, generation })
  assertResponseSession(response)
  if (token && response.status === 401) {
    await useAuthStore.getState().expireSession(generation)
    throw new ApiError("Your session expired. Please sign in again.", 401)
  }
  return response
}

async function parseError(response: Response): Promise<string> {
  const body = await response.text()
  if (body) {
    try {
      const parsed = JSON.parse(body) as { detail?: unknown }
      if (typeof parsed.detail === "string") return parsed.detail
    } catch {
      return body
    }
    return body
  }
  return `Request failed (${response.status})`
}

export class ApiError extends Error {
  readonly status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = "ApiError"
    this.status = status
  }
}

export async function postChat(
  message: string,
  sessionId: string | null,
  model?: string | null,
): Promise<ChatResponse> {
  const response = await apiFetch(`${getApiBaseUrl()}/chat`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      message,
      session_id: sessionId,
      ...(model ? { model } : {}),
    }),
  })

  if (!response.ok) {
    throw new Error(await parseError(response))
  }

  return apiJson<ChatResponse>(response)
}

function dispatchSsePart(part: string, handlers: StreamChatHandlers): boolean {
  const dataLine = part
    .split("\n")
    .map((line) => line.trimEnd())
    .find((line) => line.startsWith("data:"))
  if (!dataLine) return false
  const raw = dataLine.slice(5).trim()
  if (!raw || raw === "[DONE]") return false
  let event: {
    type?: string
    session_id?: string
    content?: string
    detail?: string
    code?: string
    citations?: Citation[]
    documents_used?: boolean
  }
  try {
    event = JSON.parse(raw) as typeof event
  } catch {
    return false
  }
  if (event.type === "session" && event.session_id) {
    handlers.onSession?.(event.session_id)
  } else if (event.type === "token" && event.content) {
    handlers.onToken?.(event.content)
  } else if (event.type === "done" && event.session_id) {
    handlers.onDone?.(event.session_id, event.citations, event.documents_used)
    return true
  } else if (event.type === "error") {
    if (event.code === "session_expired") void useAuthStore.getState().expireSession(useAuthStore.getState().sessionGeneration)
    const detail = event.detail || "Failed to stream chat reply"
    handlers.onError?.(detail, event.code)
    throw new Error(detail)
  }
  return false
}

export async function streamChat(
  message: string,
  sessionId: string | null,
  handlers: StreamChatHandlers,
  model?: string | null,
  rag?: RagOptions | null,
): Promise<void> {
  const turnId = crypto.randomUUID()
  const response = await apiFetch(`${getApiBaseUrl()}/chat/stream`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json", Accept: "text/event-stream" }),
    body: JSON.stringify({
      message,
      session_id: sessionId,
      turn_id: turnId,
      ...(model ? { model } : {}),
      ...(rag ? { rag } : {}),
    }),
    signal: handlers.signal,
  })

  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  if (!response.body) {
    throw new Error("Streaming response had no body")
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  let terminal = false

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })

      const parts = buffer.split("\n\n")
      buffer = parts.pop() ?? ""

      for (const part of parts) {
        assertResponseSession(response)
        terminal = dispatchSsePart(part, handlers) || terminal
      }
    }

    buffer += decoder.decode()
    if (buffer.trim()) {
      assertResponseSession(response)
      terminal = dispatchSsePart(buffer, handlers) || terminal
    }
    if (!terminal && !handlers.signal?.aborted) {
      throw new Error("Streaming response ended before a terminal event")
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export async function listSessions(): Promise<SessionSummary[]> {
  const response = await apiFetch(`${getApiBaseUrl()}/sessions`, {
    headers: await authHeaders(),
  })
  if (!response.ok) {
    throw new ApiError(await parseError(response), response.status)
  }
  const body = (await apiJson(response)) as { sessions: SessionSummary[] }
  return body.sessions
}

export async function getSession(
  sessionId: string,
  signal?: AbortSignal,
): Promise<SessionHistoryResponse> {
  const response = await apiFetch(`${getApiBaseUrl()}/sessions/${encodeURIComponent(sessionId)}`, {
    headers: await authHeaders(),
    signal,
  })
  if (!response.ok) {
    throw new ApiError(await parseError(response), response.status)
  }
  return apiJson<SessionHistoryResponse>(response)
}

export async function putSessionRagScope(
  sessionId: string,
  documentIds: string[],
): Promise<string[]> {
  const response = await apiFetch(
    `${getApiBaseUrl()}/sessions/${encodeURIComponent(sessionId)}/rag-scope`,
    {
      method: "PUT",
      headers: await authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ document_ids: documentIds }),
    },
  )
  if (!response.ok) {
    throw new ApiError(await parseError(response), response.status)
  }
  const body = (await apiJson(response)) as { document_ids: string[] }
  return body.document_ids
}

export async function deleteSession(sessionId: string): Promise<void> {
  const response = await apiFetch(`${getApiBaseUrl()}/sessions/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
    headers: await authHeaders(),
  })
  if (!response.ok && response.status !== 404) {
    throw new Error(await parseError(response))
  }
}

export type HealthResponse = {
  status: string
  app: string
  environment: string
  model?: string
}

export async function getHealth(): Promise<HealthResponse> {
  const response = await apiFetch(`${getApiBaseUrl()}/health`)
  if (!response.ok) {
    throw new Error(`Health check failed (${response.status})`)
  }
  return apiJson<HealthResponse>(response)
}

export async function listModels(): Promise<ModelListResponse> {
  const response = await apiFetch(`${getApiBaseUrl()}/models`)
  if (!response.ok) {
    throw new Error(`Failed to load models (${response.status})`)
  }
  return apiJson<ModelListResponse>(response)
}

export async function listRagBackends(): Promise<RagBackendListResponse> {
  const response = await apiFetch(`${getApiBaseUrl()}/rag/backends`, {
    headers: await authHeaders(),
  })
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  return apiJson<RagBackendListResponse>(response)
}

export async function getRagSettings(): Promise<RagSettings> {
  const response = await apiFetch(`${getApiBaseUrl()}/rag/settings`, {
    headers: await authHeaders(),
  })
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  return apiJson<RagSettings>(response)
}

export async function putRagSettings(update: Partial<RagSettings>): Promise<RagSettings> {
  const response = await apiFetch(`${getApiBaseUrl()}/rag/settings`, {
    method: "PUT",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(update),
  })
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  return apiJson<RagSettings>(response)
}

export async function listDocuments(): Promise<DocumentRecord[]> {
  const response = await apiFetch(`${getApiBaseUrl()}/documents`, {
    headers: await authHeaders(),
  })
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  const body = (await apiJson(response)) as { documents: DocumentRecord[] }
  return body.documents
}

export async function deleteDocument(documentId: string): Promise<DocumentRecord> {
  const response = await apiFetch(`${getApiBaseUrl()}/documents/${encodeURIComponent(documentId)}`, {
    method: "DELETE",
    headers: await authHeaders(),
  })
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  return apiJson<DocumentRecord>(response)
}

export async function getDocumentFile(
  documentId: string,
  disposition: "inline" | "attachment" = "inline",
  signal?: AbortSignal,
): Promise<DocumentFileResponse> {
  const response = await apiFetch(
    `${getApiBaseUrl()}/documents/${encodeURIComponent(documentId)}/file?disposition=${disposition}`,
    { headers: await authHeaders(), signal },
  )
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  return apiJson<DocumentFileResponse>(response)
}

export async function getDocumentFigure(
  documentId: string,
  ordinal: number,
  signal?: AbortSignal,
): Promise<DocumentFileResponse> {
  const response = await apiFetch(
    `${getApiBaseUrl()}/documents/${encodeURIComponent(documentId)}/figures/${ordinal}`,
    { headers: await authHeaders(), signal },
  )
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  return apiJson<DocumentFileResponse>(response)
}

export type DocumentEventHandlers = {
  onSnapshot?: (documents: DocumentRecord[]) => void
  onDocument?: (document: DocumentRecord) => void
  onDeleted?: (documentId: string) => void
  signal?: AbortSignal
}

function dispatchDocumentSsePart(part: string, handlers: DocumentEventHandlers): void {
  const dataLine = part
    .split("\n")
    .map((line) => line.trimEnd())
    .find((line) => line.startsWith("data:"))
  if (!dataLine) return
  const raw = dataLine.slice(5).trim()
  if (!raw) return
  let event: {
    code?: string
    type?: string
    documents?: DocumentRecord[]
    document?: DocumentRecord
    document_id?: string
  }
  try {
    event = JSON.parse(raw) as typeof event
  } catch {
    return
  }
  if (event.type === "error" && event.code === "session_expired") {
    void useAuthStore.getState().expireSession(useAuthStore.getState().sessionGeneration)
    throw new ApiError("Your session expired. Please sign in again.", 401)
  }
  if (event.type === "snapshot" && event.documents) {
    handlers.onSnapshot?.(event.documents)
  } else if (event.type === "document" && event.document) {
    handlers.onDocument?.(event.document)
  } else if (event.type === "deleted" && event.document_id) {
    handlers.onDeleted?.(event.document_id)
  }
}

export async function watchDocuments(handlers: DocumentEventHandlers): Promise<void> {
  const response = await apiFetch(`${getApiBaseUrl()}/documents/events`, {
    headers: await authHeaders({ Accept: "text/event-stream" }),
    signal: handlers.signal,
  })
  if (!response.ok) {
    throw new ApiError(await parseError(response), response.status)
  }
  if (!response.body) {
    throw new Error("Streaming response had no body")
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const parts = buffer.split("\n\n")
      buffer = parts.pop() ?? ""
      for (const part of parts) {
        assertResponseSession(response)
        dispatchDocumentSsePart(part, handlers)
      }
    }
    buffer += decoder.decode()
    if (buffer.trim()) {
      assertResponseSession(response)
      dispatchDocumentSsePart(buffer, handlers)
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export async function reindexDocument(
  documentId: string,
  vectorBackend: VectorBackend,
): Promise<DocumentRecord> {
  const response = await apiFetch(
    `${getApiBaseUrl()}/documents/${encodeURIComponent(documentId)}/reindex`,
    {
      method: "POST",
      headers: await authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ vector_backend: vectorBackend }),
    },
  )
  if (!response.ok) {
    throw new Error(await parseError(response))
  }
  return apiJson<DocumentRecord>(response)
}

export async function retryDocument(documentId: string, vectorBackend?: VectorBackend): Promise<DocumentRecord> {
  const response = await apiFetch(`${getApiBaseUrl()}/documents/${encodeURIComponent(documentId)}/retry`, {
    method: "POST", headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(vectorBackend ? { vector_backend: vectorBackend } : {}),
  })
  if (!response.ok) throw new ApiError(await parseError(response), response.status)
  return apiJson<DocumentRecord>(response)
}

async function sha256Hex(file: File): Promise<string> {
  const buffer = await file.arrayBuffer()
  const digest = await crypto.subtle.digest("SHA-256", buffer)
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("")
}

export function inferMimeType(file: File): string {
  const type = (file.type || "").toLowerCase()
  if (type && type !== "application/octet-stream") {
    if (type === "image/jpg" || type === "image/pjpeg") return "image/jpeg"
    if (type === "text/x-markdown" || type === "text/x-web-markdown") return "text/markdown"
    return type
  }
  const name = file.name.toLowerCase()
  if (name.endsWith(".pdf")) return "application/pdf"
  if (name.endsWith(".html") || name.endsWith(".htm")) return "text/html"
  if (name.endsWith(".md") || name.endsWith(".markdown")) return "text/markdown"
  if (name.endsWith(".txt")) return "text/plain"
  if (name.endsWith(".jpg") || name.endsWith(".jpeg")) return "image/jpeg"
  if (name.endsWith(".png")) return "image/png"
  if (name.endsWith(".webp")) return "image/webp"
  if (name.endsWith(".avif")) return "image/avif"
  return type || "application/octet-stream"
}

function putWithProgress(
  url: string,
  headers: Record<string, string>,
  body: File,
  onProgress?: (pct: number) => void,
  signal?: AbortSignal,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    const onAbort = () => xhr.abort()
    const settle = (callback: () => void) => {
      signal?.removeEventListener("abort", onAbort)
      callback()
    }
    xhr.open("PUT", url)
    for (const [key, value] of Object.entries(headers)) {
      xhr.setRequestHeader(key, value)
    }
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress?.(Math.round((event.loaded / event.total) * 100))
      }
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        settle(resolve)
        return
      }
      settle(() => reject(new Error(`Upload failed (${xhr.status})`)))
    }
    xhr.onerror = () =>
      settle(() =>
        reject(
          new Error(
            "Could not upload the file to storage. If you use a custom domain, add it to CORS_ALLOWED_ORIGINS and re-apply Terraform so the documents bucket allows signed PUTs.",
          ),
        ),
      )
    xhr.onabort = () => settle(() => reject(new DOMException("Aborted", "AbortError")))
    signal?.addEventListener("abort", onAbort, { once: true })
    if (signal?.aborted) {
      xhr.abort()
      return
    }
    xhr.send(body)
  })
}

export async function uploadDocument(
  file: File,
  vectorBackend?: VectorBackend | null,
  options?: {
    onProgress?: (pct: number) => void
    onStarted?: (documentId: string) => void
    signal?: AbortSignal
  },
): Promise<DocumentRecord> {
  const checksum = await sha256Hex(file)
  const start = await apiFetch(`${getApiBaseUrl()}/documents/uploads`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      filename: file.name,
      mime_type: inferMimeType(file),
      size_bytes: file.size,
      checksum_sha256: checksum,
      ...(vectorBackend ? { vector_backend: vectorBackend } : {}),
    }),
    signal: options?.signal,
  })
  if (!start.ok) {
    throw new Error(await parseError(start))
  }
  const upload = (await apiJson(start)) as {
    document_id: string
    upload_url: string
    headers: Record<string, string>
    already_indexed?: boolean
  }
  if (upload.already_indexed) {
    const existing = await apiFetch(
      `${getApiBaseUrl()}/documents/${encodeURIComponent(upload.document_id)}`,
      { headers: await authHeaders(), signal: options?.signal },
    )
    if (!existing.ok) throw new Error(await parseError(existing))
    return apiJson<DocumentRecord>(existing)
  }
  options?.onStarted?.(upload.document_id)
  try {
    await putWithProgress(
      upload.upload_url,
      upload.headers,
      file,
      options?.onProgress,
      options?.signal,
    )
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error
    if (error instanceof Error && error.message.startsWith("Upload failed")) throw error
    throw new Error(
      "Could not upload the file to storage. If you use a custom domain, add it to CORS_ALLOWED_ORIGINS and re-apply Terraform so the documents bucket allows signed PUTs.",
    )
  }
  const complete = await apiFetch(
    `${getApiBaseUrl()}/documents/${encodeURIComponent(upload.document_id)}/complete`,
    {
      method: "POST",
      headers: await authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ checksum_sha256: checksum }),
      signal: options?.signal,
    },
  )
  if (!complete.ok) {
    throw new Error(await parseError(complete))
  }
  return apiJson<DocumentRecord>(complete)
}
