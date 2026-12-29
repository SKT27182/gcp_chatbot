import path from "node:path"
import { fileURLToPath } from "node:url"
import { defineConfig } from "vitest/config"

const __dirname = path.dirname(fileURLToPath(import.meta.url))

export default defineConfig({
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  test: {
    env: { VITE_API_BASE_URL: "https://api.example" },
    environment: "jsdom",
    exclude: ["e2e/**", "node_modules/**", "dist/**"],
  },
})
