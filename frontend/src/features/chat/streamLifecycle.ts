export function finishCurrentStream(isCurrent: () => boolean, finish: () => void): boolean {
  if (!isCurrent()) return false
  finish()
  return true
}
