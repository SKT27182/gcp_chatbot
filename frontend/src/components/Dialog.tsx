import * as DialogPrimitive from "@radix-ui/react-dialog"
import type { ReactNode } from "react"

type DialogProps = {
  open: boolean
  onClose: () => void
  children: ReactNode
  className?: string
  overlayClassName?: string
  labelledBy?: string
  zIndexClassName?: string
}

export function Dialog({
  open,
  onClose,
  children,
  className = "",
  overlayClassName = "",
  labelledBy,
  zIndexClassName = "z-50",
}: DialogProps) {
  return (
    <DialogPrimitive.Root
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose()
      }}
    >
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay
          className={`fixed inset-0 ${zIndexClassName} bg-black/60 backdrop-blur-xs ${overlayClassName}`}
        />
        <div
          className={`pointer-events-none fixed inset-0 ${zIndexClassName} flex items-center justify-center p-4`}
        >
          <DialogPrimitive.Content
            aria-modal="true"
            aria-labelledby={labelledBy}
            className={`pointer-events-auto relative ${className}`}
          >
            {children}
          </DialogPrimitive.Content>
        </div>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}
