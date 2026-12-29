import { describe, expect, it, vi } from "vitest"
import { abortOnCleanup } from "./useDocumentUpload"

describe("upload cleanup", () => {
  it("aborts the active upload controller", () => {
    const controller = new AbortController()
    const abort = vi.spyOn(controller, "abort")

    abortOnCleanup(controller)()

    expect(abort).toHaveBeenCalledOnce()
    expect(controller.signal.aborted).toBe(true)
  })
})
