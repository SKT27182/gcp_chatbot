import { describe, expect, it, vi } from "vitest"
import { finishCurrentStream } from "./streamLifecycle"

describe("finishCurrentStream", () => {
  it("does not clear a newer stream", () => {
    const finish = vi.fn()

    expect(finishCurrentStream(() => false, finish)).toBe(false)
    expect(finish).not.toHaveBeenCalled()
  })
})
