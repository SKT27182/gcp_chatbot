import { initializeApp, type FirebaseApp } from "firebase/app"
import {
  connectAuthEmulator,
  getAuth,
  GoogleAuthProvider,
  GithubAuthProvider,
  type Auth,
} from "firebase/auth"

const firebaseConfig = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY as string | undefined,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN as string | undefined,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID as string | undefined,
  appId: import.meta.env.VITE_FIREBASE_APP_ID as string | undefined,
}

function configReady(): boolean {
  return Boolean(
    firebaseConfig.apiKey &&
      firebaseConfig.authDomain &&
      firebaseConfig.projectId &&
      firebaseConfig.appId,
  )
}

let app: FirebaseApp | null = null
let auth: Auth | null = null
let emulatorConnected = false

export function getFirebaseAuth(): Auth {
  if (!configReady()) {
    throw new Error(
      "Firebase Auth is not configured. Set VITE_FIREBASE_API_KEY, VITE_FIREBASE_AUTH_DOMAIN, VITE_FIREBASE_PROJECT_ID, and VITE_FIREBASE_APP_ID in frontend/.env",
    )
  }
  if (!app) {
    app = initializeApp(firebaseConfig)
    auth = getAuth(app)
    const emulatorHost = import.meta.env.VITE_FIREBASE_AUTH_EMULATOR_URL as
      | string
      | undefined
    if (emulatorHost && !emulatorConnected) {
      connectAuthEmulator(auth, emulatorHost, { disableWarnings: true })
      emulatorConnected = true
    }
  }
  return auth!
}

export function isFirebaseConfigured(): boolean {
  return configReady()
}

export const googleProvider = new GoogleAuthProvider()
export const githubProvider = new GithubAuthProvider()
