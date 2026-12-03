import { createRouter, createWebHashHistory } from 'vue-router'
import { useAuth } from './auth'
import AppShell from './components/AppShell.vue'
import LoginView from './views/LoginView.vue'
import DashboardView from './views/DashboardView.vue'
import UsersView from './views/UsersView.vue'
import UserDetailView from './views/UserDetailView.vue'
import MerchantSettingsView from './views/MerchantSettingsView.vue'
import MerchantStatsView from './views/MerchantStatsView.vue'
import MerchantProductsView from './views/MerchantProductsView.vue'
import AdminAnalyticsView from './views/AdminAnalyticsView.vue'
import AdminOperationsView from './views/AdminOperationsView.vue'
import AdminVoicesView from './views/AdminVoicesView.vue'
import AdminFlowsView from './views/AdminFlowsView.vue'
import AdminProviderConfigView from './views/AdminProviderConfigView.vue'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/dashboard' },
    { path: '/login', component: LoginView, meta: { public: true } },
    {
      path: '/',
      component: AppShell,
      children: [
        { path: 'dashboard', component: DashboardView },
        { path: 'users', component: UsersView, meta: { admin: true } },
        { path: 'users/:userId', component: UserDetailView, meta: { admin: true } },
        { path: 'voices', component: AdminVoicesView, meta: { admin: true } },
        { path: 'flows', component: AdminFlowsView, meta: { admin: true } },
        { path: 'providers', component: AdminProviderConfigView, meta: { admin: true } },
        { path: 'analytics', component: AdminAnalyticsView, meta: { admin: true } },
        { path: 'operations', component: AdminOperationsView, meta: { admin: true } },
        { path: 'settings', component: MerchantSettingsView, meta: { merchant: true } },
        { path: 'products', component: MerchantProductsView, meta: { merchant: true } },
        { path: 'stats', component: MerchantStatsView, meta: { merchant: true } },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuth()
  if (auth.loading.value) await auth.resume()
  if (to.meta.public && auth.isAuthenticated.value) return '/dashboard'
  if (!to.meta.public && !auth.isAuthenticated.value) return '/login'
  if (to.meta.admin && auth.role.value !== 'platform_admin') return '/dashboard'
  if (to.meta.merchant && auth.role.value !== 'merchant') return '/dashboard'
  return true
})

export default router
