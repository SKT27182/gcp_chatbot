import { defineConfig, devices } from "@playwright/test"

const baseURL = process.env.PLAYWRIGHT_BASE_URL

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  retries: 0,
  use: {
    baseURL: baseURL || "http://127.0.0.1:4173",
    trace: "off",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: baseURL
    ? undefined
    : {
        command: "pnpm dev --host 127.0.0.1 --port 4173",
        url: "http://127.0.0.1:4173",
        reuseExistingServer: true,
        env: {
          VITE_API_BASE_URL: "http://api.test",
          VITE_FIREBASE_API_KEY: "fake-api-key",
          VITE_FIREBASE_AUTH_DOMAIN: "demo-phase4.firebaseapp.com",
          VITE_FIREBASE_PROJECT_ID: "demo-phase4",
          VITE_FIREBASE_APP_ID: "1:123:web:test",
          VITE_FIREBASE_AUTH_EMULATOR_URL: "http://127.0.0.1:9099",
        },
      },
})
