import { describe, expect, it } from "vitest"

function citationsFromReply(reply: string, count: number): number[] {
  const used = new Set<number>()
  for (const match of reply.matchAll(/\[(\d+)\]/g)) {
    const n = Number(match[1])
    if (n >= 1 && n <= count) used.add(n)
  }
  return [...used].sort((a, b) => a - b)
}

describe("citation markers", () => {
  it("extracts used citation indexes", () => {
    expect(citationsFromReply("See [1] and [3].", 3)).toEqual([1, 3])
    expect(citationsFromReply("none", 2)).toEqual([])
  })
})
