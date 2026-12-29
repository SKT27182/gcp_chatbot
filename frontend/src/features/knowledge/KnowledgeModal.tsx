import {
  CheckSquare,
  Download,
  Eye,
  FileImage,
  FileText,
  Filter,
  Loader2,
  Search,
  Settings,
  Square,
  Trash2,
  Upload,
  X,
} from "lucide-react"
import type { ReactNode } from "react"
import { useEffect, useMemo, useRef, useState, type DragEvent } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  deleteDocument,
  getDocumentFile,
  getRagSettings,
  isDocumentRetrievable,
  isDocumentTerminal,
  listRagBackends,
  MAX_RAG_DOCUMENTS,
  putRagSettings,
  putSessionRagScope,
  reindexDocument,
  retryDocument,
  type DocumentRecord,
  type ChunkingStrategy,
  type VectorBackend,
} from "@/lib/api"
import { DRAFT_SESSION_KEY, useChatStore } from "@/stores/chatStore"
import { cn } from "@/lib/utils"
import { Dialog } from "@/components/Dialog"
import { useAuthStore } from "@/stores/authStore"
import { documentQueryKey, ragSettingsQueryKey } from "@/lib/queryKeys"

const IMAGE_TYPES = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/avif",
])

const TEXT_TYPES = new Set(["text/plain", "text/markdown", "text/html"])

const ACCEPT = [
  "application/pdf",
  "text/html",
  "text/markdown",
  "text/plain",
  ".md",
  ".txt",
  ".html",
  ".pdf",
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/avif",
].join(",")

export type FilterStatus = "all" | "ready" | "in_progress" | "failed"

type KnowledgeModalProps = {
  open: boolean
  onClose: () => void
  documents: DocumentRecord[]
  uploadPercents: Record<string, number>
  onFiles: (files: File[]) => void
  uploading: boolean
  error: string | null
  documentLoadError?: boolean
  onRetryDocuments?: () => void
}

function formatBytes(bytes: number, decimals = 1): string {
  if (bytes === 0) return "0 B"
  const k = 1024
  const dm = decimals < 0 ? 0 : decimals
  const sizes = ["B", "KB", "MB", "GB"]
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(dm))} ${sizes[i]}`
}

export function KnowledgeModal({
  open,
  onClose,
  documents,
  uploadPercents,
  onFiles,
  uploading,
  error,
  documentLoadError = false,
  onRetryDocuments,
}: KnowledgeModalProps) {
  const queryClient = useQueryClient()
  const uid = useAuthStore((state) => state.user?.uid)
  const captureSession = () => ({ uid: useAuthStore.getState().user?.uid, generation: useAuthStore.getState().sessionGeneration })
  const isCurrent = (owner: ReturnType<typeof captureSession> | undefined) => !!owner &&
    owner.uid === useAuthStore.getState().user?.uid && owner.generation === useAuthStore.getState().sessionGeneration
  const fileRef = useRef<HTMLInputElement | null>(null)
  const sessionId = useChatStore((s) => s.sessionId)
  const documentIdsBySession = useChatStore((s) => s.documentIdsBySession)
  const setSessionDocumentIds = useChatStore((s) => s.setSessionDocumentIds)

  const [showChunking, setShowChunking] = useState(false)
  const [chunkStrategy, setChunkStrategy] = useState<ChunkingStrategy>("recursive")
  const [chunkSize, setChunkSize] = useState("512")
  const [chunkOverlap, setChunkOverlap] = useState("50")
  const chunkingEdited = useRef(false)
  const [dragging, setDragging] = useState(false)
  const [confirmId, setConfirmId] = useState<string | null>(null)
  const [preview, setPreview] = useState<DocumentRecord | null>(null)
  const [searchQuery, setSearchQuery] = useState("")
  const [filterStatus, setFilterStatus] = useState<FilterStatus>("all")
  const [actionError, setActionError] = useState<string | null>(null)

  const backendsQuery = useQuery({
    queryKey: ["rag-backends"],
    queryFn: listRagBackends,
    staleTime: 60_000,
    enabled: open,
  })
  const settingsQuery = useQuery({
    queryKey: ragSettingsQueryKey(uid),
    queryFn: getRagSettings,
    staleTime: 30_000,
    enabled: open,
    refetchInterval: (query) => open && query.state.data?.rebuild_pending ? 5_000 : false,
  })
  useEffect(() => { chunkingEdited.current = false }, [uid])
  useEffect(() => {
    const chunking = settingsQuery.data?.chunking
    if (chunking && !chunkingEdited.current) {
      setChunkStrategy(chunking.strategy)
      setChunkSize(String(chunking.chunk_size))
      setChunkOverlap(String(chunking.chunk_overlap))
    }
  }, [settingsQuery.data?.chunking, uid])
  const size = Number(chunkSize)
  const overlap = Number(chunkOverlap)
  const chunkingValid = chunkSize !== "" && chunkOverlap !== "" && Number.isInteger(size) &&
    size >= 64 && size <= 4096 && Number.isInteger(overlap) && overlap >= 0 && overlap < size
  const chunkingChanged = settingsQuery.data?.chunking && (
    chunkStrategy !== settingsQuery.data.chunking.strategy || size !== settingsQuery.data.chunking.chunk_size ||
    overlap !== settingsQuery.data.chunking.chunk_overlap)
  const strategyDescription: Record<ChunkingStrategy, string> = {
    fixed: "Uniform windows with the overlap you choose.",
    recursive: "Prefers paragraph breaks, then lines, sentences and words to fit the size.",
    paragraph: "Prefers paragraph boundaries and retains available section context.",
    sentence: "Prefers complete sentences when fitting text into chunks.",
    semantic: "Uses embedding similarity to find topic changes. Adds embedding calls and processing time.",
  }
  const settingsMutation = useMutation({
    mutationFn: putRagSettings,
    onMutate: async (update) => {
      const owner = captureSession()
      const key = ragSettingsQueryKey(uid)
      await queryClient.cancelQueries({ queryKey: key })
      if (!isCurrent(owner)) return { key, previous: undefined, owner }
      const previous = queryClient.getQueryData(key)
      if (previous && typeof previous === "object") {
        queryClient.setQueryData(key, { ...previous, ...update })
      }
      return { key, previous, owner }
    },
    onError: (err, _update, context) => {
      if (!isCurrent(context?.owner)) return
      if (context?.previous) queryClient.setQueryData(context.key, context.previous)
      setActionError((err as Error).message || "Failed to save Knowledge settings")
    },
    onSuccess: (settings, _update, context) => {
      if (!isCurrent(context?.owner)) return
      if (_update.chunking) {
        chunkingEdited.current = false
        setChunkStrategy(settings.chunking.strategy)
        setChunkSize(String(settings.chunking.chunk_size))
        setChunkOverlap(String(settings.chunking.chunk_overlap))
      }
      queryClient.setQueryData(ragSettingsQueryKey(uid), settings)
      void queryClient.invalidateQueries({ queryKey: documentQueryKey(uid) })
    },
    onSettled: (_settings, _error, _update, context) => {
      if (!isCurrent(context?.owner)) return
      void queryClient.invalidateQueries({ queryKey: ragSettingsQueryKey(uid) })
    },
  })
  const scopeMutation = useMutation({
    mutationFn: ({ sid, ids }: { sid: string; ids: string[]; previous: string[] }) =>
      putSessionRagScope(sid, ids),
    onMutate: captureSession,
    onSuccess: (ids, variables, owner) => {
      if (!isCurrent(owner)) return
      setSessionDocumentIds(variables.sid, ids)
    },
    onError: (err, variables, owner) => {
      if (!isCurrent(owner)) return
      setSessionDocumentIds(variables.sid, variables.previous)
      setActionError((err as Error).message || "Failed to save document selection")
    },
  })

  const backends = backendsQuery.data?.backends ?? [
    { id: "firestore" as const, label: "Firestore", default: true, available: true },
  ]
  const backend = settingsQuery.data?.default_backend ?? "firestore"

  const deleteMutation = useMutation({
    mutationFn: deleteDocument,
    onMutate: captureSession,
    onSuccess: async (doc, _variables, owner) => {
      if (!isCurrent(owner)) return
      queryClient.setQueryData<DocumentRecord[]>(documentQueryKey(uid), (prev) =>
        (prev ?? []).filter((item) => item.document_id !== doc.document_id),
      )
      const { sessionId: sid, documentIdsBySession: bySession, setSessionDocumentIds: setIds } =
        useChatStore.getState()
      const key = sid ?? DRAFT_SESSION_KEY
      const ids = bySession[key]
      if (ids?.includes(doc.document_id)) {
        const next = ids.filter((id) => id !== doc.document_id)
        setIds(sid, next)
        if (sid) {
          try {
            await putSessionRagScope(sid, next)
          } catch (err) {
            if (!isCurrent(owner)) return
            setActionError(
              (err as Error).message || "Document deleted, but chat scope refresh failed",
            )
          }
        }
      }
      if (isCurrent(owner)) setConfirmId(null)
    },
    onError: (err, _variables, owner) => { if (isCurrent(owner)) setActionError((err as Error).message || "Failed to delete document") },
  })
  const reindexMutation = useMutation({
    mutationFn: ({ id, target }: { id: string; target: VectorBackend }) => reindexDocument(id, target),
    onMutate: captureSession,
    onSuccess: (doc, _variables, owner) => {
      if (!isCurrent(owner)) return
      queryClient.setQueryData<DocumentRecord[]>(documentQueryKey(uid), (prev) => upsertDoc(prev ?? [], doc))
    },
    onError: (err, _variables, owner) => { if (isCurrent(owner)) setActionError((err as Error).message || "Failed to reindex document") },
  })

  const retryMutation = useMutation({
    mutationFn: ({ id, target }: { id: string; target?: VectorBackend }) => retryDocument(id, target),
    onMutate: captureSession,
    onSuccess: (doc, _variables, owner) => {
      if (!isCurrent(owner)) return
      queryClient.setQueryData<DocumentRecord[]>(documentQueryKey(uid), (prev) => upsertDoc(prev ?? [], doc))
    },
    onError: (err, _variables, owner) => { if (isCurrent(owner)) setActionError((err as Error).message || "Could not retry document") },
  })

  const readyDocs = useMemo(
    () => documents.filter(isDocumentRetrievable),
    [documents],
  )
  const inProgressDocs = useMemo(
    () => documents.filter((doc) => !isDocumentTerminal(doc.status)),
    [documents],
  )
  const failedDocs = useMemo(
    () => documents.filter((doc) => ["failed", "delete_failed"].includes(doc.status)),
    [documents],
  )

  const scopeKey = sessionId ?? DRAFT_SESSION_KEY
  const selected = documentIdsBySession[scopeKey] ?? []
  const allSelected =
    readyDocs.length > 0 &&
    readyDocs.every((doc) => selected.includes(doc.document_id))
  const selectedSet = new Set(selected)
  const overCap = !allSelected && selectedSet.size > MAX_RAG_DOCUMENTS

  const filteredDocs = useMemo(() => {
    return documents.filter((doc) => {
      // Filter by status
      if (filterStatus === "ready" && doc.status !== "ready") return false
      if (
        filterStatus === "in_progress" &&
        isDocumentTerminal(doc.status)
      )
        return false
      if (
        filterStatus === "failed" &&
        !["failed", "delete_failed"].includes(doc.status)
      )
        return false

      // Filter by query
      if (searchQuery.trim()) {
        return doc.filename.toLowerCase().includes(searchQuery.toLowerCase())
      }
      return true
    })
  }, [documents, filterStatus, searchQuery])

  function toggleOne(doc: DocumentRecord) {
    if (doc.status !== "ready" || scopeMutation.isPending) return
    const current = [...selectedSet]
    const next = current.includes(doc.document_id)
      ? current.filter((id) => id !== doc.document_id)
      : [...current, doc.document_id]
    saveScope(next)
  }

  function selectAllReady() {
    if (!scopeMutation.isPending) {
      saveScope(readyDocs.map((doc) => doc.document_id))
    }
  }

  function deselectAllReady() {
    if (!scopeMutation.isPending) saveScope([])
  }

  function saveScope(ids: string[]) {
    const unique = [...new Set(ids)].slice(0, MAX_RAG_DOCUMENTS)
    const previous = documentIdsBySession[scopeKey] ?? []
    setSessionDocumentIds(sessionId, unique)
    if (sessionId) {
      scopeMutation.mutate({ sid: sessionId, ids: unique, previous })
    }
  }

  function dropFiles(event: DragEvent) {
    event.preventDefault()
    setDragging(false)
    const files = Array.from(event.dataTransfer.files)
    if (files.length) onFiles(files)
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      labelledBy="knowledge-dialog-title"
      className="flex max-h-[85vh] w-full max-w-3xl flex-col overflow-y-auto rounded-3xl border border-border/80 bg-card shadow-2xl animate-in slide-in-from-bottom-2"
    >
        {/* Header */}
        <div className="flex shrink-0 items-center justify-between border-b border-border/60 px-6 py-4">
          <div>
            <h2 id="knowledge-dialog-title" className="text-base font-bold tracking-tight text-foreground flex items-center gap-2">
              Document Manager
            </h2>
            <p className="text-xs text-muted-foreground">
              Upload, preview, download, delete, and select knowledge documents for your chat.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close document manager"
            className="flex h-8 w-8 items-center justify-center rounded-full text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Action Toolbar */}
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border/40 bg-muted/20 px-6 py-3">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              disabled={uploading}
              className="inline-flex items-center gap-1.5 rounded-xl bg-primary px-3.5 py-1.5 text-xs font-semibold text-primary-foreground hover:bg-primary/90 disabled:opacity-40 transition-all shadow-xs"
            >
              {uploading ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Upload className="h-3.5 w-3.5" />
              )}
              Upload Document
            </button>
            <input
              ref={fileRef}
              type="file"
              multiple
              accept={ACCEPT}
              className="hidden"
              onChange={(event) => {
                const files = Array.from(event.target.files ?? [])
                event.target.value = ""
                if (files.length) onFiles(files)
              }}
            />

            <button
              type="button"
              onClick={selectAllReady}
              disabled={readyDocs.length === 0 || selectedSet.size === readyDocs.length}
              className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-40 transition-colors"
              title="Select all ready documents"
            >
              <CheckSquare className="h-3.5 w-3.5 text-primary" />
              Select all
            </button>

            <button
              type="button"
              onClick={deselectAllReady}
              disabled={readyDocs.length === 0 || selectedSet.size === 0}
              className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-40 transition-colors"
              title="Deselect all documents"
            >
              <Square className="h-3.5 w-3.5 text-muted-foreground" />
              Deselect all
            </button>
          </div>

          <div className="flex items-center gap-2">
            {backends.length > 1 ? (
              <select
                value={backend}
                onChange={(event) => {
                  const next = event.target.value as VectorBackend
                  settingsMutation.mutate({ default_backend: next })
                }}
                disabled={settingsMutation.isPending}
                className="rounded-xl border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
              >
                {backends.map((item) => (
                  <option key={item.id} value={item.id} disabled={!item.available}>
                    Vector Store: {item.label}
                  </option>
                ))}
              </select>
            ) : (
              <span className="text-xs font-medium text-muted-foreground">
                Vector Store: Firestore
              </span>
            )}
          </div>
        </div>

        {/* Filter and Search Bar */}
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border/40 px-6 py-2.5 bg-card">
          {/* Status Filter Chips */}
          <div className="flex items-center gap-1 text-xs">
            <Filter className="h-3.5 w-3.5 text-muted-foreground mr-1" />
            <button
              type="button"
              onClick={() => setFilterStatus("all")}
              className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${
                filterStatus === "all"
                  ? "bg-primary/10 text-primary font-semibold"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              All ({documents.length})
            </button>
            <button
              type="button"
              onClick={() => setFilterStatus("ready")}
              className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${
                filterStatus === "ready"
                  ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 font-semibold"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              Ready ({readyDocs.length})
            </button>
            {inProgressDocs.length > 0 ? (
              <button
                type="button"
                onClick={() => setFilterStatus("in_progress")}
                className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${
                  filterStatus === "in_progress"
                    ? "bg-sky-500/10 text-sky-600 dark:text-sky-400 font-semibold"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                In Progress ({inProgressDocs.length})
              </button>
            ) : null}
            {failedDocs.length > 0 ? (
              <button
                type="button"
                onClick={() => setFilterStatus("failed")}
                className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${
                  filterStatus === "failed"
                    ? "bg-destructive/10 text-destructive font-semibold"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                Failed ({failedDocs.length})
              </button>
            ) : null}
          </div>

          {/* Search Bar */}
          <div className="relative flex items-center min-w-[180px]">
            <Search className="absolute left-2.5 h-3.5 w-3.5 text-muted-foreground" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search files..."
              className="w-full rounded-xl border border-border bg-background py-1 pl-8 pr-3 text-xs text-foreground placeholder:text-muted-foreground focus:border-primary focus:outline-none"
            />
            {searchQuery ? (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="Clear document search"
                className="absolute right-2 text-muted-foreground hover:text-foreground"
              >
                <X className="h-3 w-3" />
              </button>
            ) : null}
          </div>
        </div>

        <div className="shrink-0 border-b border-border/40 px-6 py-2">
          <button type="button" onClick={() => setShowChunking(value => !value)} aria-expanded={showChunking}
            aria-controls="knowledge-chunking-settings" className="inline-flex items-center gap-2 text-xs font-medium text-primary">
            <Settings className="h-3.5 w-3.5" /> Chunking settings
          </button>
          {showChunking ? (
            <form id="knowledge-chunking-settings" className="mt-3 space-y-3" onSubmit={event => {
              event.preventDefault()
              if (chunkingValid && chunkingChanged) settingsMutation.mutate({ chunking: {
                strategy: chunkStrategy, chunk_size: size, chunk_overlap: overlap,
              } })
            }}>
              <p className="text-xs text-muted-foreground">One strategy for your entire library and future uploads. Saving rebuilds indexed documents using their saved parsed content.</p>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <label className="text-xs">Strategy
                  <select aria-label="Chunking strategy" value={chunkStrategy} onChange={event => { chunkingEdited.current = true; setChunkStrategy(event.target.value as ChunkingStrategy) }}
                    className="mt-1 w-full rounded border border-border bg-background p-2" disabled={settingsMutation.isPending || !settingsQuery.data}>
                    <option value="recursive">Recursive</option><option value="fixed">Fixed-size</option>
                    <option value="paragraph">Paragraph / section-aware</option><option value="sentence">Sentence-aware</option>
                    <option value="semantic">Semantic</option>
                  </select>
                </label>
                <label className="text-xs">Chunk size (approx. tokens)
                  <input aria-label="Chunk size" type="number" min={64} max={4096} step={1} value={chunkSize}
                    onChange={event => { chunkingEdited.current = true; setChunkSize(event.target.value) }} className="mt-1 w-full rounded border border-border bg-background p-2" disabled={settingsMutation.isPending || !settingsQuery.data} />
                </label>
                <label className="text-xs">Overlap (approx. tokens)
                  <input aria-label="Chunk overlap" type="number" min={0} max={Math.max(0, size - 1)} step={1} value={chunkOverlap}
                    onChange={event => { chunkingEdited.current = true; setChunkOverlap(event.target.value) }} className="mt-1 w-full rounded border border-border bg-background p-2" disabled={settingsMutation.isPending || !settingsQuery.data} />
                </label>
              </div>
              <p className="text-xs text-muted-foreground">{strategyDescription[chunkStrategy]} Sizes estimate one token per four characters. Maximum 1,000 chunks per document.</p>
              {!chunkingValid ? <p className="text-xs text-destructive" role="alert">Size must be 64–4,096. Overlap must be zero or greater and smaller than size.</p> : null}
              <div className="flex items-center gap-3">
                <button type="submit" disabled={!chunkingValid || !chunkingChanged || settingsMutation.isPending || !settingsQuery.data}
                  className="rounded bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-50">
                  {settingsMutation.isPending ? "Saving…" : "Save and rebuild library"}
                </button>
                {settingsQuery.data?.rebuild_pending ? <span className="text-xs text-muted-foreground" role="status">Library rebuild in progress. Failed documents require manual Retry.</span> : null}
              </div>
            </form>
          ) : null}
        </div>

        {/* Info Banner */}
        <div className="flex shrink-0 items-center justify-between bg-muted/40 px-6 py-2 border-b border-border/40 text-xs">
          <span className="text-muted-foreground font-medium">
            Selected <span className="font-bold text-foreground">{selectedSet.size}</span> of{" "}
            <span className="font-bold text-foreground">{readyDocs.length}</span> ready documents for this chat
          </span>
          {allSelected ? (
            <span className="text-[11px] font-semibold text-muted-foreground">
              All currently ready documents are selected explicitly.
            </span>
          ) : overCap ? (
            <span className="text-[11px] font-semibold text-amber-600 dark:text-amber-400">
              You selected {selectedSet.size}; only the first {MAX_RAG_DOCUMENTS} are sent.
            </span>
          ) : null}
        </div>

        {/* Scrollable File List */}
        <div
          onDragOver={(event) => {
            event.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={dropFiles}
          className={cn(
            "min-h-[120px] flex-1 shrink-0 overflow-y-auto px-6 py-4 transition-colors",
            dragging && "bg-primary/5 border-2 border-dashed border-primary",
          )}
        >
          {error || actionError ? <p className="mb-3 whitespace-pre-line text-xs text-destructive bg-destructive/10 border border-destructive/20 rounded-xl p-2.5" aria-live="polite">{actionError || error}</p> : null}

          {documentLoadError ? (
            <div className="flex flex-col items-center justify-center py-12 text-center" aria-live="polite">
              <p className="text-sm font-medium text-destructive">Failed to load documents.</p>
              <button type="button" className="mt-2 text-xs text-primary underline" onClick={onRetryDocuments}>
                Retry
              </button>
            </div>
          ) : filteredDocs.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-12 text-center">
              <Upload className="h-8 w-8 text-muted-foreground/50 mb-2" />
              <p className="text-sm font-medium text-muted-foreground">
                {documents.length === 0
                  ? "No documents uploaded yet."
                  : "No documents match your search or filter."}
              </p>
              <p className="text-xs text-muted-foreground/70 mt-1">
                Drag & drop PDF, HTML, Markdown, text, or images here to ingest into Knowledge.
              </p>
            </div>
          ) : (
            <ul className="space-y-2.5">
              {filteredDocs.map((doc) => (
                <LibraryRow
                  key={doc.document_id}
                  doc={doc}
                  uploadPercent={uploadPercents[doc.document_id]}
                  checked={isDocumentRetrievable(doc) && selectedSet.has(doc.document_id)}
                  confirming={confirmId === doc.document_id}
                  backends={backends.map((item) => item.id)}
                  onToggle={() => toggleOne(doc)}
                  onView={() => setPreview(doc)}
                  onDownload={() => {
                    void downloadDoc(doc).catch((err) => {
                      setActionError((err as Error).message || "Failed to download document")
                    })
                  }}
                  onAskDelete={() => setConfirmId(doc.document_id)}
                  onCancelDelete={() => setConfirmId(null)}
                  onConfirmDelete={() => deleteMutation.mutate(doc.document_id)}
                  retrying={retryMutation.isPending}
                  onRetry={(target) => retryMutation.mutate({ id: doc.document_id, target })}
                  onReindex={(target) => reindexMutation.mutate({ id: doc.document_id, target })}
                />
              ))}
            </ul>
          )}
        </div>
      {/* Document Preview Overlay */}
      {preview ? <DocumentPreview doc={preview} onClose={() => setPreview(null)} /> : null}
    </Dialog>
  )
}

function upsertDoc(docs: DocumentRecord[], next: DocumentRecord): DocumentRecord[] {
  const rest = docs.filter((doc) => doc.document_id !== next.document_id)
  return [next, ...rest].sort(
    (a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at),
  )
}

async function downloadDoc(doc: DocumentRecord) {
  const file = await getDocumentFile(doc.document_id, "attachment")
  window.open(file.url, "_blank", "noopener,noreferrer")
}

function LibraryRow({
  doc,
  uploadPercent,
  checked,
  confirming,
  backends,
  onToggle,
  onView,
  onDownload,
  onAskDelete,
  onCancelDelete,
  onConfirmDelete,
  onReindex,
  onRetry,
  retrying,
}: {
  doc: DocumentRecord
  uploadPercent?: number
  checked: boolean
  confirming: boolean
  backends: VectorBackend[]
  onToggle: () => void
  onView: () => void
  onDownload: () => void
  onAskDelete: () => void
  onCancelDelete: () => void
  onConfirmDelete: () => void
  onReindex: (backend: VectorBackend) => void
  onRetry: (backend?: VectorBackend) => void
  retrying: boolean
}) {
  const [retryBackend, setRetryBackend] = useState<VectorBackend | "">("")
  const isImage = IMAGE_TYPES.has(doc.mime_type)
  const ready = isDocumentRetrievable(doc)
  const failed = doc.status === "failed" || doc.status === "delete_failed"
  const pct = doc.stage === "uploading" && uploadPercent != null ? uploadPercent : doc.progress
  const inFlight = !isDocumentTerminal(doc.status)

  return (
    <li
      className={cn(
        "rounded-2xl border bg-card p-3.5 transition-all shadow-xs hover:border-primary/40",
        ready ? "border-border/80" : failed ? "border-destructive/40 bg-destructive/5" : "border-primary/30 bg-primary/5",
      )}
    >
      <div className="flex items-start gap-3">
        <input
          type="checkbox"
          checked={checked}
          disabled={!ready}
          onChange={onToggle}
          aria-label={`Select ${doc.filename} for chat context`}
          className="mt-1 h-4 w-4 rounded border-border text-primary accent-primary cursor-pointer disabled:cursor-not-allowed disabled:opacity-40"
        />

        <div className="mt-0.5 shrink-0">
          {isImage ? (
            <FileImage className="h-5 w-5 text-sky-500" />
          ) : (
            <FileText className="h-5 w-5 text-primary" />
          )}
        </div>

        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex items-center justify-between gap-2">
            <p className="truncate text-xs font-semibold text-foreground">{doc.filename}</p>
            <div className="flex items-center gap-1.5 shrink-0">
              <span
                className={cn(
                  "rounded-md px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider",
                  ready
                    ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                    : failed
                    ? "bg-destructive/10 text-destructive"
                    : "bg-sky-500/10 text-sky-600 dark:text-sky-400 animate-pulse",
                )}
              >
                {stageLabel(doc)}
              </span>
            </div>
          </div>

          <p className="text-[11px] text-muted-foreground flex flex-wrap items-center gap-2">
            <span>{formatBytes(doc.size_bytes)}</span>
            {doc.chunk_count > 0 ? <span>· {doc.chunk_count} chunks</span> : null}
            {doc.progress_current != null && doc.progress_total != null ? (
              <span>
                · Page/Chunk {doc.progress_current}/{doc.progress_total}
              </span>
            ) : null}
            {doc.error_code ? (
              <span className="text-destructive">· {errorLabel(doc.error_code)}</span>
            ) : null}
          </p>

          {inFlight ? (
            <div className="mt-2 space-y-1">
              <div className="flex justify-between text-[10px] font-medium text-muted-foreground">
                <span>Processing...</span>
                <span>{Math.round(pct)}%</span>
              </div>
              <div
                className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
                role="progressbar"
                aria-label={`Upload progress for ${doc.filename}`}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(pct)}
              >
                <div
                  className="h-full rounded-full bg-primary transition-all duration-300"
                  style={{ width: `${Math.max(pct, 5)}%` }}
                />
              </div>
            </div>
          ) : null}
        </div>

        {confirming ? (
          <div className="flex items-center gap-2 text-xs shrink-0 self-center">
            <button
              type="button"
              className="rounded-lg bg-destructive px-2.5 py-1 text-[11px] font-semibold text-destructive-foreground hover:bg-destructive/90 transition-colors"
              onClick={onConfirmDelete}
            >
              Confirm Delete
            </button>
            <button
              type="button"
              className="rounded-lg border border-border px-2.5 py-1 text-[11px] font-medium text-muted-foreground hover:text-foreground transition-colors"
              onClick={onCancelDelete}
            >
              Cancel
            </button>
          </div>
        ) : (
          <div className="flex items-center gap-1 shrink-0 self-center">
            <IconButton title="Preview Document" onClick={onView} disabled={doc.status === "uploading"}>
              <Eye className="h-4 w-4" />
            </IconButton>
            <IconButton title="Download File" onClick={onDownload} disabled={doc.status === "uploading"}>
              <Download className="h-4 w-4" />
            </IconButton>
            <IconButton title="Delete Document" onClick={onAskDelete}>
              <Trash2 className="h-4 w-4 text-muted-foreground hover:text-destructive transition-colors" />
            </IconButton>
          </div>
        )}
      </div>

      {doc.status === "failed" ? (
        <div className="mt-2 pl-9 text-xs">
          {doc.cleanup_pending ? <p className="text-muted-foreground">Cleaning up the failed attempt…</p> : doc.failure_retryable ? (
            <div className="flex items-center gap-2">
              {doc.failed_operation_type === "reindex_document" ? (
                <select aria-label={`Retry backend for ${doc.filename}`} value={retryBackend} onChange={event => setRetryBackend(event.target.value as VectorBackend | "")} className="rounded border border-border bg-background p-1">
                  <option value="">Choose backend</option>
                  {backends.map(backend => <option key={backend} value={backend}>{backend === "firestore" ? "Firestore" : "Vertex Vector Search"}</option>)}
                </select>
              ) : null}
              <button type="button" disabled={retrying || (doc.failed_operation_type === "reindex_document" && !retryBackend)} className="text-primary hover:underline disabled:opacity-50" onClick={() => onRetry(retryBackend || undefined)}>Retry processing</button>
            </div>
          ) : <p className="text-muted-foreground">Correct the file, delete this failed document, and upload it again.</p>}
        </div>
      ) : null}
      {ready && !doc.operation_id && !doc.cleanup_pending && backends.includes("vertex") && doc.vector_backend !== "vertex" ? (
        <button
          type="button"
          className="mt-2 pl-9 text-[10px] font-medium text-primary hover:underline"
          onClick={() => onReindex("vertex")}
        >
          Reindex to Vertex Vector Search
        </button>
      ) : null}
      {ready && !doc.operation_id && !doc.cleanup_pending && doc.vector_backend === "vertex" ? (
        <button
          type="button"
          className="mt-2 pl-9 text-[10px] font-medium text-primary hover:underline"
          onClick={() => onReindex("firestore")}
        >
          Reindex to Firestore Vector Store
        </button>
      ) : null}
    </li>
  )
}

function IconButton({
  title,
  onClick,
  disabled,
  children,
}: {
  title: string
  onClick: () => void
  disabled?: boolean
  children: ReactNode
}) {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      disabled={disabled}
      onClick={onClick}
      className="flex h-8 w-8 items-center justify-center rounded-xl text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30 transition-colors"
    >
      {children}
    </button>
  )
}

function stageLabel(doc: DocumentRecord): string {
  if (doc.stage === "uploading") return "Uploading"
  if (doc.stage === "queued") return "Queued"
  if (doc.stage === "parsing") return "Parsing Layout"
  if (doc.stage === "chunking") return "Chunking content"
  if (doc.stage === "embedding") return "Generating Embeddings"
  if (doc.stage === "indexing") return "Indexing Vectors"
  if (doc.stage === "ready") return "Ready"
  if (doc.stage === "failed") return "Failed"
  if (doc.stage === "deleting") return "Deleting"
  return doc.status
}

function errorLabel(code: string): string {
  if (code === "too_many_pages") return "This PDF is too long to ingest in one pass."
  if (code === "too_large") return "This file is larger than the upload limit."
  if (code === "unsupported_mime") return "This file type is not supported."
  if (code === "empty_document") return "No text or figures were found in this file."
  if (code === "checksum_mismatch") return "The upload did not match the file checksum."
  if (code === "parse_failed") return "Document processing failed."
  if (code === "parse_cache_invalid") return "Saved parsed content is unavailable. Please upload a corrected copy."
  if (code === "index_failed") return "Document indexing failed."
  if (code === "attempts_exhausted") return "Processing was interrupted. Retry manually."
  if (code === "parse_unavailable") return "The processing service is temporarily unavailable."
  if (code === "invalid_utf8") return "Save this text file as UTF-8 and upload it again."
  if (code === "quota_exceeded") return "Document quota reached."
  if (code === "backend_unavailable") return "The selected vector store is not available."
  return code.replaceAll("_", " ")
}

function DocumentPreview({ doc, onClose }: { doc: DocumentRecord; onClose: () => void }) {
  const [url, setUrl] = useState<string | null>(null)
  const [text, setText] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    void (async () => {
      try {
        const file = await getDocumentFile(doc.document_id, "inline", controller.signal)
        if (TEXT_TYPES.has(doc.mime_type)) {
          const response = await fetch(file.url, { signal: controller.signal })
          setText(await response.text())
        } else {
          setUrl(file.url)
        }
      } catch (err) {
        if ((err as Error).name !== "AbortError") setError((err as Error).message)
      }
    })()
    return () => controller.abort()
  }, [doc.document_id, doc.mime_type])

  return (
    <Dialog
      open
      onClose={onClose}
      labelledBy="document-preview-title"
      zIndexClassName="z-[60]"
      className="flex max-h-[85vh] w-full max-w-4xl flex-col overflow-hidden rounded-3xl border border-border bg-card p-6 shadow-2xl animate-in fade-in zoom-in-95"
    >
        <div className="mb-4 flex items-center justify-between border-b border-border/60 pb-3">
          <div className="flex items-center gap-2">
            <Eye className="h-4 w-4 text-primary" />
            <h3 id="document-preview-title" className="truncate text-sm font-bold text-foreground">{doc.filename}</h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close document preview"
            className="flex h-8 w-8 items-center justify-center rounded-full text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        {error ? <p className="text-sm text-destructive bg-destructive/10 p-3 rounded-xl" aria-live="polite">{error}</p> : null}
        {url && IMAGE_TYPES.has(doc.mime_type) ? (
          <div className="flex justify-center items-center overflow-auto rounded-2xl bg-muted/20 p-4">
            <img src={url} alt={doc.filename} className="max-h-[65vh] w-auto object-contain rounded-xl shadow-md" />
          </div>
        ) : null}
        {url && doc.mime_type === "application/pdf" ? (
          <iframe title={doc.filename} src={url} className="h-[65vh] w-full rounded-2xl border border-border/60 bg-background" />
        ) : null}
        {text != null ? (
          <pre className="max-h-[65vh] overflow-auto whitespace-pre-wrap rounded-2xl bg-muted/30 p-4 text-xs font-mono text-foreground border border-border/60">
            {text}
          </pre>
        ) : null}
        {!error && !url && text == null ? (
          <div className="flex flex-col items-center justify-center py-16 text-muted-foreground">
            <Loader2 className="h-6 w-6 animate-spin text-primary mb-2" />
            <span className="text-xs">Loading preview...</span>
          </div>
        ) : null}
    </Dialog>
  )
}
