import { computed, ref } from 'vue'
import type { AccountUser } from './types'
import { login as apiLogin, logout as apiLogout, resumeSession } from './api'

const user = ref<AccountUser | null>(null)
const loading = ref(true)

export function useAuth() {
  const isAuthenticated = computed(() => Boolean(user.value))
  const role = computed(() => user.value?.role || null)

  async function resume(): Promise<void> {
    loading.value = true
    user.value = await resumeSession()
    loading.value = false
  }

  async function login(username: string, password: string): Promise<AccountUser> {
    const result = await apiLogin(username, password)
    user.value = result
    return result
  }

  async function logout(): Promise<void> {
    await apiLogout()
    user.value = null
  }

  return { user, role, loading, isAuthenticated, resume, login, logout }
}
