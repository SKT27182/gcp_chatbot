import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ArrowUp, Loader2, Square } from "lucide-react"
import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react"
import { ChatSidebar } from "@/features/chat/ChatSidebar"
import { MessageList } from "@/features/chat/MessageList"
import { ModelPicker } from "@/features/chat/ModelPicker"
import { deleteSession, getRagSettings, getSession, isDocumentRetrievable, listDocuments, listModels, listSessions, MAX_RAG_DOCUMENTS, putRagSettings, streamChat, type DocumentRecord, type RagOptions, type RagSettings } from "@/lib/api"
import { useAuthStore } from "@/stores/authStore"
import { buildLocalSessionSummary, DRAFT_SESSION_KEY, titleFromMessage, useChatStore } from "@/stores/chatStore"
import { useChatPrefsStore } from "@/stores/chatPrefsStore"
import { documentQueryKey, ragSettingsQueryKey } from "@/lib/queryKeys"
import { finishCurrentStream } from "@/features/chat/streamLifecycle"

import { LandingPage } from "@/features/auth/LandingPage"
import { EmailVerificationPage } from "@/features/auth/EmailVerificationPage"

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

/** Poll until the worker writes title_source=llm (or give up). */
async function waitForGeneratedTitle(opts: {
  fetchSessions: () => Promise<void>
  getTitleSource: () => string | null | undefined
  signal?: AbortSignal
}): Promise<void> {
  const delaysMs = [800, 1200, 2000, 3000, 4000, 5000]
  for (const delay of delaysMs) {
    if (opts.signal?.aborted) return
    await sleep(delay)
    if (opts.signal?.aborted) return
    await opts.fetchSessions()
    if (opts.getTitleSource() === "llm") {
      return
    }
  }
}

function ragForTurn(
  settings: RagSettings | undefined,
  sessionId: string | null,
  documentIdsBySession: Record<string, string[]>,
  documents: DocumentRecord[],
): RagOptions | undefined {
  if (!settings) return { enabled: false, document_ids: [] }
  const ready = new Set(
    documents.filter(isDocumentRetrievable).map((doc) => doc.document_id),
  )
  const selected = documentIdsBySession[sessionId ?? DRAFT_SESSION_KEY] ?? []
  const scoped = selected.filter((id) => ready.has(id)).slice(0, MAX_RAG_DOCUMENTS)
  return {
    enabled: settings.enabled && scoped.length > 0,
    backend: settings.default_backend,
    document_ids: scoped,
  }
}

export function ChatPage() {
  const queryClient = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const authLoading = useAuthStore((s) => s.loading)
  const {
    sessionId,
    messages,
    draft,
    sessions,
    setDraft,
    setSessionId,
    addMessage,
    appendToLastAssistant,
    replaceLastAssistant,
    removeLastEmptyAssistant,
    setSessions,
    upsertSession,
    removeSession,
    resetConversation,
    clearUserState,
    loadConversation,
    documentIdsBySession,
    bindDraftDocumentIds,
    setSessionDocumentIds,
  } = useChatStore()
  const sidebarOpen = useChatPrefsStore((s) => s.sidebarOpen)
  const selectedModel = useChatPrefsStore((s) => s.selectedModel)
  const setSidebarOpen = useChatPrefsStore((s) => s.setSidebarOpen)
  const setSelectedModel = useChatPrefsStore((s) => s.setSelectedModel)
  const bottomRef = useRef<HTMLDivElement | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const titlePollAbortRef = useRef<AbortController | null>(null)
  const sessionLoadAbortRef = useRef<AbortController | null>(null)
  const sessionLoadGenRef = useRef(0)
  const streamGenRef = useRef(0)
  const [loadingSessionId, setLoadingSessionId] = useState<string | null>(null)
  const [deletingSessionId, setDeletingSessionId] = useState<string | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [isStreaming, setIsStreaming] = useState(false)
  const modelsQuery = useQuery({
    queryKey: ["models"],
    queryFn: listModels,
    staleTime: 5 * 60_000,
    retry: 1,
    enabled: Boolean(user),
  })
  const docsQuery = useQuery({
    queryKey: documentQueryKey(user?.uid),
    queryFn: listDocuments,
    staleTime: 10_000,
    enabled: Boolean(user),
  })

  const ragSettingsQuery = useQuery({
    queryKey: ragSettingsQueryKey(user?.uid),
    queryFn: getRagSettings,
    staleTime: 30_000,
    enabled: Boolean(user),
  })
  const useKnowledge = ragSettingsQuery.data?.enabled ?? true
  const ragSettingsMutation = useMutation({
    mutationFn: putRagSettings,
    onMutate: async (update) => {
      const key = ragSettingsQueryKey(user?.uid)
      await queryClient.cancelQueries({ queryKey: key })
      const previous = queryClient.getQueryData<RagSettings>(key)
      if (previous) {
        queryClient.setQueryData<RagSettings>(key, { ...previous, ...update })
      }
      return { previous, key }
    },
    onError: (error, _update, context) => {
      if (context?.previous) {
        queryClient.setQueryData(context.key, context.previous)
      }
      setLoadError((error as Error).message || "Failed to save Knowledge settings")
    },
    onSuccess: (settings) => {
      queryClient.setQueryData(ragSettingsQueryKey(user?.uid), settings)
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ragSettingsQueryKey(user?.uid) })
    },
  })

  const catalog = modelsQuery.data
  useEffect(() => {
    if (!catalog) return
    const ids = new Set(catalog.models.map((m) => m.id))
    if (!selectedModel || !ids.has(selectedModel)) {
      setSelectedModel(catalog.default)
    }
  }, [catalog, selectedModel, setSelectedModel])

  const sessionsQuery = useQuery({
    queryKey: ["sessions", user?.uid ?? "anon"],
    queryFn: listSessions,
    staleTime: 15_000,
    retry: 1,
    enabled: Boolean(user),
  })

  useEffect(() => {
    if (sessionsQuery.data) {
      setSessions(sessionsQuery.data)
    }
  }, [sessionsQuery.data, setSessions])

  const invalidateActiveStream = useCallback(() => {
    streamGenRef.current += 1
    abortRef.current?.abort()
    titlePollAbortRef.current?.abort()
    abortRef.current = null
    titlePollAbortRef.current = null
    setIsStreaming(false)
  }, [])

  const authGeneration = useAuthStore(s => s.sessionGeneration)
  const lastAuthGenerationRef = useRef(authGeneration)
  const lastUidRef = useRef<string | null | undefined>(undefined)
  useEffect(() => {
    const uid = user?.uid ?? null
    if (lastUidRef.current === undefined) {
      lastUidRef.current = uid
      if (!uid) {
        clearUserState()
      }
      return
    }
    if (lastUidRef.current === uid && lastAuthGenerationRef.current === authGeneration) return
    lastAuthGenerationRef.current = authGeneration
    const previousUid = lastUidRef.current
    lastUidRef.current = uid
    invalidateActiveStream()
    sessionLoadGenRef.current += 1
    sessionLoadAbortRef.current?.abort()
    clearUserState()
    setLoadError(null)
    setLoadingSessionId(null)
    setDeletingSessionId(null)
    void queryClient.cancelQueries({ queryKey: ["sessions"] })
    void queryClient.cancelQueries({ queryKey: ragSettingsQueryKey(previousUid) })
    void queryClient.cancelQueries({ queryKey: documentQueryKey(previousUid) })
    void queryClient.removeQueries({ queryKey: ["sessions"] })
    void queryClient.removeQueries({ queryKey: ragSettingsQueryKey(previousUid) })
    void queryClient.removeQueries({ queryKey: documentQueryKey(previousUid) })
    void queryClient.removeQueries({ queryKey: ["rag-backends"] })
  }, [user?.uid, authGeneration, clearUserState, queryClient, invalidateActiveStream])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" })
  }, [messages, isStreaming])

  useEffect(() => {
    return () => {
      streamGenRef.current += 1
      abortRef.current?.abort()
      titlePollAbortRef.current?.abort()
      sessionLoadAbortRef.current?.abort()
    }
  }, [])

  async function refreshSessions() {
    await queryClient.fetchQuery({
      queryKey: ["sessions", user?.uid ?? "anon"],
      queryFn: listSessions,
    })
  }

  async function handleSubmit(event?: FormEvent<HTMLFormElement>) {
    if (event) event.preventDefault()
    const message = draft.trim()
    if (!message || isStreaming || !user) return

    const fallbackTitle = titleFromMessage(message)
    setLoadError(null)
    setDraft("")
    addMessage({ role: "user", content: message })
    addMessage({ role: "assistant", content: "", status: "streaming" })
    setIsStreaming(true)

    const controller = new AbortController()
    abortRef.current = controller
    const streamGen = streamGenRef.current
    const streamIsCurrent = () => streamGen === streamGenRef.current
    let activeSessionId = sessionId
    let assistantText = ""
    let completed = false

    try {
      await streamChat(
        message,
        sessionId,
        {
          signal: controller.signal,
          onSession: (id) => {
            if (!streamIsCurrent()) return
            activeSessionId = id
            bindDraftDocumentIds(id)
            setSessionId(id)
            // User turn is already persisted on the server at this point.
            upsertSession({
              session_id: id,
              title: fallbackTitle,
              preview: "",
              updated_at: new Date().toISOString(),
              title_source: "fallback",
            })
          },
          onToken: (chunk) => {
            if (!streamIsCurrent()) return
            assistantText += chunk
            appendToLastAssistant(chunk)
          },
          onDone: (id, citations) => {
            if (!streamIsCurrent()) return
            completed = true
            activeSessionId = id
            setSessionId(id)
            replaceLastAssistant({ content: assistantText, status: "done", citations })
            upsertSession(buildLocalSessionSummary(id, message, assistantText || "…"))
            void queryClient.invalidateQueries({ queryKey: ["sessions"] })

            const titleSource = useChatStore
              .getState()
              .sessions.find((s) => s.session_id === id)?.title_source
            if (titleSource !== "llm") {
              titlePollAbortRef.current?.abort()
              const poll = new AbortController()
              titlePollAbortRef.current = poll
              void waitForGeneratedTitle({
                signal: poll.signal,
                fetchSessions: refreshSessions,
                getTitleSource: () =>
                  useChatStore.getState().sessions.find((s) => s.session_id === id)?.title_source,
              })
            }
          },
          onError: (detail) => {
            if (!streamIsCurrent()) return
            replaceLastAssistant({
              content: detail || "Failed to generate a reply. Please try again.",
              status: "error",
            })
          },
        },
        selectedModel,
        ragForTurn(ragSettingsQuery.data, sessionId, documentIdsBySession, docsQuery.data ?? []),
      )
    } catch (error) {
      if (!streamIsCurrent()) return
      if ((error as Error).name === "AbortError") {
        if (!assistantText) {
          removeLastEmptyAssistant()
        } else {
          replaceLastAssistant({ content: assistantText, status: "cancelled" })
        }
      } else {
        // onError already replaced the bubble for SSE errors; cover HTTP/network throws.
        const detail = (error as Error).message || "Failed to send message"
        replaceLastAssistant({ content: detail, status: "error" })
      }
    } finally {
      if (finishCurrentStream(streamIsCurrent, () => setIsStreaming(false))) {
        abortRef.current = null
        if (activeSessionId && !completed) {
          // Refresh sidebar after abort/error — user message is in Firestore.
          upsertSession({
            session_id: activeSessionId,
            title: fallbackTitle,
            preview: assistantText ? titleFromMessage(assistantText) : "",
            updated_at: new Date().toISOString(),
          })
          void queryClient.invalidateQueries({ queryKey: ["sessions"] })
        }
      }
    }
  }

  function handleStop() {
    abortRef.current?.abort()
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault()
      void handleSubmit()
    }
  }

  function handlePromptSelect(promptText: string) {
    if (isStreaming || !user) return
    setDraft(promptText)
    textareaRef.current?.focus()
  }

  async function handleSelectSession(id: string) {
    if (!user || id === sessionId || loadingSessionId) return
    invalidateActiveStream()
    setLoadError(null)
    setLoadingSessionId(id)
    sessionLoadGenRef.current += 1
    const loadGen = sessionLoadGenRef.current
    sessionLoadAbortRef.current?.abort()
    const controller = new AbortController()
    sessionLoadAbortRef.current = controller
    const loadIsCurrent = () => loadGen === sessionLoadGenRef.current
    try {
      const history = await getSession(id, controller.signal)
      if (!loadIsCurrent()) return
      const chatMessages = history.messages
        .filter((m) => m.role === "user" || m.role === "assistant")
        .map((m) => ({
          role: m.role as "user" | "assistant",
          content: m.content,
          citations: m.citations,
        }))
      loadConversation(history.session_id, chatMessages)
      setSessionDocumentIds(history.session_id, history.rag_document_ids ?? [])
      // Do not overwrite server/LLM titles from the first user message.
      if (window.matchMedia("(max-width: 767px)").matches) {
        setSidebarOpen(false)
      }
    } catch (error) {
      if (!loadIsCurrent() || (error as Error).name === "AbortError") return
      setLoadError((error as Error).message || "Failed to load chat")
    } finally {
      if (loadIsCurrent()) {
        sessionLoadAbortRef.current = null
        setLoadingSessionId(null)
      }
    }
  }

  function handleNewChat() {
    invalidateActiveStream()
    sessionLoadGenRef.current += 1
    sessionLoadAbortRef.current?.abort()
    resetConversation()
    setLoadError(null)
    if (window.matchMedia("(max-width: 767px)").matches) {
      setSidebarOpen(false)
    }
  }

  async function handleDeleteSession(id: string) {
    const generation = useAuthStore.getState().sessionGeneration
    const stillCurrent = () => generation === useAuthStore.getState().sessionGeneration
    const title =
      (sessionsQuery.data ?? sessions).find((s) => s.session_id === id)?.title || "this chat"
    if (!window.confirm(`Delete “${title}”? This removes the whole conversation permanently.`)) {
      return
    }
    if (id === sessionId) {
      invalidateActiveStream()
      sessionLoadGenRef.current += 1
      sessionLoadAbortRef.current?.abort()
    }
    setLoadError(null)
    setDeletingSessionId(id)
    try {
      await deleteSession(id)
      if (!stillCurrent()) return
      removeSession(id)
      void queryClient.invalidateQueries({ queryKey: ["sessions"] })
    } catch (error) {
      if (!stillCurrent() || (error as Error).name === "AbortError") return
      setLoadError((error as Error).message || "Failed to delete chat")
    } finally {
      if (stillCurrent()) setDeletingSessionId(null)
    }
  }

  if (authLoading) {
    return (
      <div className="flex h-screen w-full items-center justify-center bg-background text-foreground">
        <Loader2 className="h-8 w-8 animate-spin text-primary" />
      </div>
    )
  }

  if (!user) {
    return <LandingPage />
  }

  const authEmulator = Boolean(import.meta.env.VITE_FIREBASE_AUTH_EMULATOR_URL)
  if (
    !authEmulator &&
    !user.emailVerified &&
    user.providerData.some((p) => p.providerId === "password")
  ) {
    return <EmailVerificationPage />
  }

  const displaySessions = user ? sessions : []
  const inputDisabled = isStreaming || Boolean(loadingSessionId) || !user || authLoading

  return (
    <div className="flex h-full min-h-0 bg-background text-foreground">
      <ChatSidebar
        open={sidebarOpen}
        sessions={displaySessions}
        activeSessionId={sessionId}
        loadingSessionId={loadingSessionId}
        deletingSessionId={deletingSessionId}
        onNewChat={handleNewChat}
        onSelectSession={(id) => void handleSelectSession(id)}
        onDeleteSession={(id) => void handleDeleteSession(id)}
        onToggleSidebar={() => setSidebarOpen(!sidebarOpen)}
      />

      <div className="relative flex min-w-0 flex-1 flex-col h-full overflow-hidden">
        <main className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <MessageList
            messages={messages}
            isPending={isStreaming}
            onSelectPrompt={handlePromptSelect}
          />
          <div ref={bottomRef} />
        </main>

        <footer className="w-full shrink-0 pb-4 pt-2 px-3 sm:px-4">
          <div className="mx-auto max-w-3xl">
            {!user && !authLoading ? (
              <p className="mb-2 text-center text-xs text-muted-foreground">
                Sign in from the sidebar to chat and save history.
              </p>
            ) : null}
            {loadError ? (
              <p className="mb-2 text-center text-xs text-destructive">{loadError}</p>
            ) : null}

            <form
              onSubmit={(e) => void handleSubmit(e)}
              className="relative flex flex-col rounded-2xl border border-border/80 bg-card p-3 shadow-lg transition-all focus-within:border-primary/60 focus-within:ring-1 focus-within:ring-primary/40"
            >
              <textarea
                ref={textareaRef}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={user ? "Type your message here..." : "Sign in to start chatting..."}
                rows={1}
                disabled={inputDisabled}
                className="w-full resize-none border-0 bg-transparent px-2 py-1 text-sm text-foreground placeholder:text-muted-foreground/60 focus:outline-none focus:ring-0 min-h-[44px] max-h-[160px]"
              />

              <div className="flex items-center justify-between pt-2 px-1 border-t border-border/30">
                <div className="flex items-center gap-2">
                  <ModelPicker
                    models={catalog?.models ?? []}
                    selectedId={selectedModel}
                    loading={modelsQuery.isPending}
                    error={modelsQuery.isError}
                    disabled={isStreaming || Boolean(loadingSessionId)}
                    onSelect={setSelectedModel}
                  />
                  <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
                    <input
                      type="checkbox"
                      checked={useKnowledge}
                      onChange={(event) => {
                        const enabled = event.target.checked
                        ragSettingsMutation.mutate({ enabled })
                      }}
                      disabled={
                        isStreaming ||
                        ragSettingsQuery.isPending ||
                        ragSettingsMutation.isPending
                      }
                      className="h-3 w-3 accent-primary"
                    />
                    Knowledge
                  </label>
                </div>

                {isStreaming ? (
                  <button
                    type="button"
                    onClick={handleStop}
                    className="flex h-8 w-8 items-center justify-center rounded-full bg-destructive text-destructive-foreground shadow-sm transition-all hover:bg-destructive/90"
                    title="Stop generating"
                  >
                    <Square className="h-3.5 w-3.5 fill-current" />
                  </button>
                ) : (
                  <button
                    type="submit"
                    disabled={inputDisabled || !draft.trim()}
                    className="flex h-8 w-8 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-sm transition-all hover:bg-primary/90 disabled:opacity-30 disabled:hover:bg-primary"
                    title="Send message"
                  >
                    {authLoading ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <ArrowUp className="h-4 w-4 stroke-[2.5]" />
                    )}
                  </button>
                )}
              </div>
            </form>
          </div>
        </footer>
      </div>
    </div>
  )
}
