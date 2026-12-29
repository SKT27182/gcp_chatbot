import { Loader2, Settings, Upload } from "lucide-react"
import { lazy, Suspense, useEffect, useState } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import {
  ApiError,
  isDocumentTerminal,
  listDocuments,
  watchDocuments,
  type DocumentRecord,
} from "@/lib/api"
import { useDocumentUpload } from "@/features/knowledge/useDocumentUpload"
import { useAuthStore } from "@/stores/authStore"
import { documentQueryKey } from "@/lib/queryKeys"

const KnowledgeModal = lazy(() =>
  import("@/features/knowledge/KnowledgeModal").then((module) => ({
    default: module.KnowledgeModal,
  })),
)

function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException("Aborted", "AbortError"))
      return
    }
    const timer = window.setTimeout(done, ms)
    function done() {
      signal.removeEventListener("abort", abort)
      resolve()
    }
    function abort() {
      window.clearTimeout(timer)
      reject(new DOMException("Aborted", "AbortError"))
    }
    signal.addEventListener("abort", abort, { once: true })
  })
}

function upsertDoc(docs: DocumentRecord[], next: DocumentRecord): DocumentRecord[] {
  const rest = docs.filter((doc) => doc.document_id !== next.document_id)
  return [next, ...rest].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
}

function isInFlight(doc: DocumentRecord): boolean {
  return !isDocumentTerminal(doc.status) || !!doc.cleanup_pending
}

export function KnowledgePanel() {
  const queryClient = useQueryClient()
  const uid = useAuthStore((state) => state.user?.uid)
  const [open, setOpen] = useState(false)
  const { handleFiles, uploading, uploadPercents, error } = useDocumentUpload()

  const docsQuery = useQuery({
    queryKey: documentQueryKey(uid),
    queryFn: listDocuments,
    staleTime: 10_000,
  })

  const docs = docsQuery.data ?? []
  const inFlight = docs.some(isInFlight)
  const shouldWatch = open || uploading || inFlight

  useEffect(() => {
    if (!shouldWatch) return
    const abort = new AbortController()
    let stopped = false
    let attempt = 0

    async function loop() {
      while (!stopped && !abort.signal.aborted) {
        try {
          await watchDocuments({
            signal: abort.signal,
            onSnapshot: (documents) => {
              queryClient.setQueryData(documentQueryKey(uid), documents)
            },
            onDocument: (document) => {
              queryClient.setQueryData<DocumentRecord[]>(documentQueryKey(uid), (prev) =>
                upsertDoc(prev ?? [], document),
              )
            },
            onDeleted: (documentId) => {
              queryClient.setQueryData<DocumentRecord[]>(documentQueryKey(uid), (prev) =>
                (prev ?? []).filter((doc) => doc.document_id !== documentId),
              )
            },
          })
          attempt = 0
        } catch (err) {
          if (abort.signal.aborted || (err as Error).name === "AbortError") return
          if (err instanceof ApiError && err.status >= 400 && err.status < 500) return
        }
        if (stopped || abort.signal.aborted) return
        const base = Math.min(30_000, 1000 * 2 ** attempt)
        attempt += 1
        try {
          await abortableDelay(base * (0.75 + Math.random() * 0.5), abort.signal)
        } catch {
          return
        }
      }
    }
    void loop()
    return () => {
      stopped = true
      abort.abort()
    }
  }, [shouldWatch, queryClient, uid])

  const ready = docs.filter((doc) => doc.status === "ready").length
  const active = docs.filter((doc) => !isDocumentTerminal(doc.status)).length

  function onFiles(files: File[]) {
    setOpen(true)
    void handleFiles(files)
  }

  return (
    <div className="border-t border-sidebar-border px-3 py-3">
      <div className="mb-1 flex items-center justify-between">
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="text-left"
        >
          <p className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
            Knowledge
          </p>
          <p className="text-[11px] text-muted-foreground">
            {docsQuery.isError
              ? "Documents unavailable"
              : docs.length === 0
              ? "No documents"
              : `${ready} ready${active ? ` · ${active} in progress` : ""}`}
          </p>
        </button>
        <div className="flex items-center gap-0.5">
          <button
            type="button"
            onClick={() => setOpen(true)}
            className="rounded p-1 text-muted-foreground hover:text-sidebar-foreground transition-colors"
            title="Upload document"
          >
            {uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
          </button>
          <button
            type="button"
            onClick={() => setOpen(true)}
            className="rounded p-1 text-muted-foreground hover:text-sidebar-foreground transition-colors"
            title="Knowledge Settings & Document Manager"
          >
            <Settings className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
      {docsQuery.isError && !open ? (
        <p className="text-[10px] text-destructive" aria-live="polite">
          Failed to load documents.{" "}
          <button type="button" className="underline" onClick={() => void docsQuery.refetch()}>
            Retry
          </button>
        </p>
      ) : error && !open ? <p className="text-[10px] text-destructive" aria-live="polite">{error}</p> : null}
      <Suspense fallback={null}>
        <KnowledgeModal
          open={open}
          onClose={() => setOpen(false)}
          documents={docs}
          uploadPercents={uploadPercents}
          onFiles={onFiles}
          uploading={uploading}
          error={error}
          documentLoadError={docsQuery.isError}
          onRetryDocuments={() => void docsQuery.refetch()}
        />
      </Suspense>
    </div>
  )
}
