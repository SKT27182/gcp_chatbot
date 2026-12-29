import { expect, test } from "@playwright/test"

const baseURL = process.env.PLAYWRIGHT_BASE_URL

test("hosted SPA serves the chat shell", async ({ page }) => {
  test.skip(
    !baseURL,
    "Set PLAYWRIGHT_BASE_URL to the Hosting or Vite URL to run this smoke test",
  )
  await page.goto("/")
  await expect(page.locator("body")).toBeVisible()
})

test.describe("authenticated emulator flow", () => {
  test.skip(Boolean(baseURL), "The emulator flow runs only against the local CI server")

  test.beforeAll(async () => {
    await fetch("http://127.0.0.1:9099/emulator/v1/projects/demo-phase4/accounts", {
      method: "DELETE",
    })
    const created = await fetch(
      "http://127.0.0.1:9099/identitytoolkit.googleapis.com/v1/accounts:signUp?key=fake-api-key",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: "phase4@example.com",
          password: "Phase4-test-password!",
          returnSecureToken: true,
        }),
      },
    )
    if (!created.ok) throw new Error(`Auth emulator signup failed: ${created.status}`)
    await created.json()
  })

  test("signs in and completes an authenticated SSE chat", async ({ page }) => {
    let sawAuthorization = false
    let sawAppSession = false
    let settings = { enabled: true, default_backend: "firestore", chunking_revision: 0,
      rebuild_pending: false, chunking: { strategy: "recursive", chunk_size: 512, chunk_overlap: 50 } }
    await page.route("http://api.test/**", async (route) => {
      const request = route.request()
      if (request.headers().authorization?.startsWith("Bearer ")) {
        sawAuthorization = true
      }
      const path = new URL(request.url()).pathname
      if (path === "/chat/stream" && request.headers()["x-app-session"] === "browser-session") sawAppSession = true
      const headers = {
        "Access-Control-Allow-Origin": "http://127.0.0.1:4173",
        "Content-Type": "application/json",
      }
      if (path === "/auth/session" || path === "/auth/activity") {
        const now = Date.now() / 1000
        await route.fulfill({ headers, body: JSON.stringify({ token: "browser-session", server_time: now,
          idle_expires_at: now + 3600, absolute_expires_at: now + 86400 }) })
      } else if (path === "/models") {
        await route.fulfill({
          headers,
          body: JSON.stringify({
            models: [
              {
                id: "vertex_ai/gemini-3.5-flash-lite",
                family: "gemini",
                label: "Gemini",
                location: "global",
              },
            ],
            default: "vertex_ai/gemini-3.5-flash-lite",
          }),
        })
      } else if (path === "/sessions") {
        await route.fulfill({ headers, body: JSON.stringify({ sessions: [] }) })
      } else if (path === "/documents") {
        await route.fulfill({ headers, body: JSON.stringify({ documents: [] }) })
      } else if (path === "/rag/settings") {
        if (request.method() === "PUT") settings = { ...settings, ...request.postDataJSON() }
        await route.fulfill({
          headers,
          body: JSON.stringify(settings),
        })
      } else if (path === "/rag/backends") {
        await route.fulfill({ headers, body: JSON.stringify({ default: "firestore",
          backends: [{ id: "firestore", label: "Firestore", default: true, available: true }] }) })
      } else if (path === "/chat/stream") {
        await route.fulfill({
          headers: {
            ...headers,
            "Content-Type": "text/event-stream",
          },
          body:
            'data: {"type":"session","session_id":"session-1"}\n\n' +
            'data: {"type":"token","content":"Authenticated reply"}\n\n' +
            'data: {"type":"done","session_id":"session-1","citations":[]}\n\n',
        })
      } else {
        await route.fulfill({ status: 404, headers, body: "{}" })
      }
    })

    await page.goto("/")
    await page.locator('input[type="email"]').fill("phase4@example.com")
    await page.locator('input[type="password"]').fill("Phase4-test-password!")
    await page.getByRole("button", { name: "Sign In with Email" }).click()
    await expect(page.getByPlaceholder("Type your message here...")).toBeVisible()
    await page.getByPlaceholder("Type your message here...").fill("Hello")
    await page.getByTitle("Send message").click()
    await expect(page.getByText("Authenticated reply")).toBeVisible()
    expect(sawAuthorization).toBe(true)
    expect(sawAppSession).toBe(true)
    await page.getByTitle("Knowledge Settings & Document Manager").click()
    await page.getByRole("button", { name: "Chunking settings" }).click()
    await page.getByLabel("Chunking strategy").selectOption("sentence")
    await page.getByLabel("Chunk size", { exact: true }).fill("384")
    await page.getByLabel("Chunk overlap").fill("30")
    // Trusted browser inputs exercise the real capture listener; synthetic
    // unit-test change events cannot reproduce auth-state publication races.
    await expect(page.getByLabel("Chunk size", { exact: true })).toHaveValue("384")
    await expect(page.getByLabel("Chunk overlap")).toHaveValue("30")
    await page.getByRole("button", { name: "Save and rebuild library" }).click()
    await expect.poll(() => settings.chunking).toEqual({ strategy: "sentence", chunk_size: 384, chunk_overlap: 30 })
  })
})
