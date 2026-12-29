import { useEffect, useRef, useState } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import {
  deleteDocument,
  getRagSettings,
  inferMimeType,
  uploadDocument,
  type DocumentRecord,
  type VectorBackend,
} from "@/lib/api"
import { documentQueryKey, ragSettingsQueryKey } from "@/lib/queryKeys"
import { useAuthStore } from "@/stores/authStore"

const MAX_DOCUMENTS = 25
const MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
const MAX_PDF_BYTES = 100 * 1024 * 1024
const SUPPORTED_TYPES = new Set([
  "application/pdf",
  "text/html",
  "text/markdown",
  "text/plain",
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/avif",
])

export function validateUpload(file: File): string | null {
  const mime = inferMimeType(file)
  if (!SUPPORTED_TYPES.has(mime)) return "Unsupported file type"
  const limit = mime === "application/pdf" ? MAX_PDF_BYTES : MAX_DOCUMENT_BYTES
  if (file.size <= 0) return "File is empty"
  if (file.size > limit) return `File exceeds the ${limit / 1024 / 1024} MB limit`
  return null
}

export function abortOnCleanup(controller: AbortController): () => void {
  return () => controller.abort()
}

function upsertDoc(docs: DocumentRecord[], next: DocumentRecord): DocumentRecord[] {
  const rest = docs.filter((doc) => doc.document_id !== next.document_id)
  return [next, ...rest].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
}

export function useDocumentUpload() {
  const queryClient = useQueryClient()
  const uid = useAuthStore((state) => state.user?.uid)
  const sessionGeneration = useAuthStore((state) => state.sessionGeneration)
  const abortRef = useRef<AbortController | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [uploading, setUploading] = useState(false)
  const [uploadPercents, setUploadPercents] = useState<Record<string, number>>({})

  const settingsQuery = useQuery({
    queryKey: ragSettingsQueryKey(uid),
    queryFn: getRagSettings,
    staleTime: 30_000,
  })

  useEffect(
    () => () => {
      if (abortRef.current) abortOnCleanup(abortRef.current)()
    },
    [uid, sessionGeneration],
  )

  async function handleFiles(files: File[]) {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    setUploading(true)
    setError(null)
    const backend: VectorBackend = settingsQuery.data?.default_backend ?? "firestore"
    const currentCount =
      queryClient.getQueryData<DocumentRecord[]>(documentQueryKey(uid))?.length ?? 0
    const generation = useAuthStore.getState().sessionGeneration
    const stillCurrent = () => useAuthStore.getState().user?.uid === uid && useAuthStore.getState().sessionGeneration === generation
    const errors: string[] = []
    const accepted = files.slice(0, Math.max(0, MAX_DOCUMENTS - currentCount))
    if (accepted.length < files.length) {
      errors.push(`Only ${accepted.length} file(s) fit the ${MAX_DOCUMENTS}-document limit.`)
    }
    try {
      for (const file of accepted) {
        if (controller.signal.aborted) break
        let startedId = ""
        const validationError = validateUpload(file)
        if (validationError) {
          errors.push(`${file.name}: ${validationError}`)
          continue
        }
        try {
          await uploadDocument(file, backend, {
            signal: controller.signal,
            onStarted: (documentId) => {
              if (!stillCurrent()) return
              const now = new Date().toISOString()
              const optimistic: DocumentRecord = {
                document_id: documentId,
                user_id: uid ?? "",
                filename: file.name,
                mime_type: inferMimeType(file),
                size_bytes: file.size,
                checksum_sha256: "",
                status: "uploading",
                stage: "uploading",
                progress: 0,
                progress_current: null,
                progress_total: null,
                vector_backend: backend,
                chunk_count: 0,
                error_code: null,
                source_uri: "",
                created_at: now,
                updated_at: now,
              }
              queryClient.setQueryData<DocumentRecord[]>(documentQueryKey(uid), (prev) =>
                upsertDoc(prev ?? [], optimistic),
              )
              startedId = documentId
            },
            onProgress: (pct) => {
              if (!startedId || !stillCurrent()) return
              setUploadPercents((current) => ({ ...current, [startedId]: pct }))
            },
          })
        } catch (err) {
          if (startedId && stillCurrent()) {
            try {
              await deleteDocument(startedId)
            } catch {
              // Server-side stale-upload reconciliation is the final fallback.
            }
          }
          if ((err as Error).name === "AbortError" || !stillCurrent()) break
          errors.push(`${file.name}: ${(err as Error).message || "Upload failed"}`)
          if (startedId && stillCurrent()) {
            queryClient.setQueryData<DocumentRecord[]>(documentQueryKey(uid), (prev) =>
              (prev ?? []).filter((doc) => doc.document_id !== startedId),
            )
          }
        } finally {
          if (startedId && stillCurrent()) {
            setUploadPercents((current) => {
              const next = { ...current }
              delete next[startedId]
              return next
            })
          }
        }
      }
    } finally {
      if (abortRef.current === controller && stillCurrent()) {
        abortRef.current = null
        setError(errors.length ? errors.join("\n") : null)
        setUploading(false)
      }
      if (stillCurrent()) void queryClient.invalidateQueries({ queryKey: documentQueryKey(uid) })
    }
  }

  return { handleFiles, uploading, uploadPercents, error, setError }
}
