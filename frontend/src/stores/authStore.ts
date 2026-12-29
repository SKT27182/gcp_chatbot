import { create } from "zustand"
import {
  createUserWithEmailAndPassword,
  EmailAuthProvider,
  onIdTokenChanged,
  reauthenticateWithCredential,
  sendEmailVerification,
  sendPasswordResetEmail,
  signInWithEmailAndPassword,
  signInWithPopup,
  updatePassword,
  verifyBeforeUpdateEmail,
  type User,
} from "firebase/auth"
import {
  getFirebaseAuth,
  githubProvider,
  googleProvider,
  isFirebaseConfigured,
} from "@/lib/firebase"

import { AuthSessionManager, type SessionWarning } from "@/lib/authSession"

type AuthState = {
  sessionToken: string | null
  sessionGeneration: number
  sessionWarning: SessionWarning
  expireSession: (generation: number) => Promise<void>
  recordActivity: () => void

  user: User | null
  loading: boolean
  error: string | null
  configured: boolean
  init: () => () => void
  clearError: () => void
  signInEmail: (email: string, password: string) => Promise<void>
  signUpEmail: (email: string, password: string) => Promise<void>
  sendPasswordReset: (email: string) => Promise<void>
  sendVerificationEmail: () => Promise<void>
  reloadUser: () => Promise<boolean>
  requestEmailChange: (newEmail: string) => Promise<void>
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>
  signInGoogle: () => Promise<void>
  signInGithub: () => Promise<void>
  logout: () => Promise<void>
  getIdToken: () => Promise<string | null>
}

export const useAuthStore = create<AuthState>((set, get) => ({
  user: null,
  sessionToken: null,
  sessionGeneration: 0,
  sessionWarning: null,
  expireSession: (generation) => manager.expire(generation),
  recordActivity: () => manager.recordActivity(),
  loading: true,
  error: null,
  configured: isFirebaseConfigured(),

  init: () => {
    if (!isFirebaseConfigured()) {
      set({ loading: false, configured: false, user: null })
      return () => undefined
    }
    const auth = getFirebaseAuth()
    const detach = manager.attach()
    const unsub = onIdTokenChanged(auth, (user) => { void manager.observe(user) })
    return () => { unsub(); detach() }
  },

  clearError: () => set({ error: null }),

  signInEmail: async (email, password) => {
    set({ error: null, loading: true })
    manager.beginAuthentication()
    try {
      const cred = await signInWithEmailAndPassword(getFirebaseAuth(), email, password)
      await manager.start(cred.user)
    } catch (error) {
      await manager.logout()
      set({ error: (error as Error).message || "Sign-in failed", loading: false })
      throw error
    }
    finally { manager.authenticating = false }
  },

  signUpEmail: async (email, password) => {
    set({ error: null, loading: true })
    manager.beginAuthentication()
    try {
      const cred = await createUserWithEmailAndPassword(getFirebaseAuth(), email, password)
      await manager.start(cred.user)
      if (cred.user && !cred.user.emailVerified) {
        try {
          await sendEmailVerification(cred.user)
        } catch {
          // send verification error non-fatal during signup
        }
      }
    } catch (error) {
      await manager.logout()
      set({ error: (error as Error).message || "Sign-up failed", loading: false })
      throw error
    }
    finally { manager.authenticating = false }
  },

  sendPasswordReset: async (email) => {
    set({ error: null })
    try {
      await sendPasswordResetEmail(getFirebaseAuth(), email)
    } catch (error) {
      set({ error: (error as Error).message || "Failed to send password reset email", loading: false })
      throw error
    }
  },

  sendVerificationEmail: async () => {
    const user = get().user
    if (!user) throw new Error("No user signed in")
    set({ error: null })
    try {
      await sendEmailVerification(user)
    } catch (error) {
      set({ error: (error as Error).message || "Failed to send verification email" })
      throw error
    }
  },

  reloadUser: async () => {
    const auth = getFirebaseAuth()
    const currentUser = auth.currentUser
    if (!currentUser) return false
    await currentUser.reload()
    try {
      await currentUser.getIdToken(true)
    } catch {
      // ignore token refresh error if offline
    }
    const updatedUser = auth.currentUser
    if (!updatedUser) return false

    // Shallow clone to trigger Zustand equality check and React re-render
    const userCopy = Object.assign(Object.create(Object.getPrototypeOf(updatedUser)), updatedUser)
    if (manager.valid() && get().user?.uid === updatedUser.uid) set({ user: userCopy })
    return updatedUser.emailVerified
  },

  requestEmailChange: async (newEmail) => {
    const user = get().user
    if (!user) throw new Error("No user signed in")
    set({ error: null })
    try {
      await verifyBeforeUpdateEmail(user, newEmail)
    } catch (error) {
      set({ error: (error as Error).message || "Failed to send email change verification" })
      throw error
    }
  },

  changePassword: async (currentPassword, newPassword) => {
    const user = get().user
    if (!user || !user.email) throw new Error("No user signed in")
    set({ error: null })
    try {
      const credential = EmailAuthProvider.credential(user.email, currentPassword)
      manager.beginAuthentication()
      try {
        await reauthenticateWithCredential(user, credential)
        await manager.start(user)
        await updatePassword(user, newPassword)
      } finally { manager.authenticating = false }
    } catch (error) {
      if (!manager.session) await manager.logout()
      set({ error: (error as Error).message || "Failed to update password", loading: false })
      throw error
    }
  },

  signInGoogle: async () => {
    set({ error: null, loading: true })
    manager.beginAuthentication()
    try {
      const cred = await signInWithPopup(getFirebaseAuth(), googleProvider)
      await manager.start(cred.user)
    } catch (error) {
      await manager.logout()
      set({ error: (error as Error).message || "Google sign-in failed", loading: false })
      throw error
    }
    finally { manager.authenticating = false }
  },

  signInGithub: async () => {
    set({ error: null, loading: true })
    manager.beginAuthentication()
    try {
      const cred = await signInWithPopup(getFirebaseAuth(), githubProvider)
      await manager.start(cred.user)
    } catch (error) {
      await manager.logout()
      set({ error: (error as Error).message || "GitHub sign-in failed", loading: false })
      throw error
    }
    finally { manager.authenticating = false }
  },

  logout: async () => {
    set({ error: null })
    await manager.logout()
  },

  getIdToken: async () => {
    const user = get().user
    if (!user || !manager.valid()) return null
    const generation = get().sessionGeneration
    const token = await user.getIdToken()
    if (get().sessionGeneration !== generation || !manager.valid()) throw new DOMException("Login changed", "AbortError")
    return token
  },
}))


const manager = new AuthSessionManager((user, session, generation, warning, message) => {
  useAuthStore.setState({ user, sessionToken: session?.token ?? null, sessionGeneration: generation,
    sessionWarning: warning, loading: manager.authenticating && !user,
    ...(message ? { error: message } : user ? { error: null } : {}) })
})
