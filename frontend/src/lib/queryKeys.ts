export const documentQueryKey = (uid: string | null | undefined) =>
  ["documents", uid ?? "anon"] as const

export const ragSettingsQueryKey = (uid: string | null | undefined) =>
  ["rag-settings", uid ?? "anon"] as const
