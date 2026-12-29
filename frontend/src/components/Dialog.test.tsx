import { cleanup, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { Dialog } from "./Dialog"

afterEach(() => cleanup())

describe("Dialog", () => {
  it("exposes dialog semantics and closes on Escape", () => {
    const onClose = vi.fn()
    render(
      <Dialog open onClose={onClose} labelledBy="title">
        <h2 id="title">Library</h2>
        <button type="button">Inside</button>
      </Dialog>,
    )
    expect(screen.getByRole("dialog").getAttribute("aria-modal")).toBe("true")
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it("closes only the topmost nested dialog on Escape", () => {
    const closeOuter = vi.fn()
    const closeInner = vi.fn()
    render(
      <>
        <Dialog open onClose={closeOuter} labelledBy="outer-title">
          <h2 id="outer-title">Outer</h2>
        </Dialog>
        <Dialog open onClose={closeInner} labelledBy="inner-title">
          <h2 id="inner-title">Inner</h2>
        </Dialog>
      </>,
    )

    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }))
    expect(closeInner).toHaveBeenCalledOnce()
    expect(closeOuter).not.toHaveBeenCalled()
  })
})
