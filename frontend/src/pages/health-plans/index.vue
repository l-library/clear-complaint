<template><QWorkspace ref="workspace" /></template>

<script setup lang="ts">
import { onLoad } from '@dcloudio/uni-app'
import { ref } from 'vue'
// #ifdef H5
import { onMounted, onUnmounted } from 'vue'
// #endif
// #ifdef MP-WEIXIN
import { watch } from 'vue'
// #endif
import QWorkspace from '@/components/QWorkspace.vue'
import { useLiveWorkspaceStore } from '@/stores/liveWorkspace'

const workspace = ref<InstanceType<typeof QWorkspace> | null>(null)
const store = useLiveWorkspaceStore()
onLoad((options) => {
  store.openWorkspace('plans')
  if (options?.tab === 'follow_up' || options?.tab === 'medication' || options?.tab === 'all') store.selectedPlanTab = options.tab
})

// #ifdef H5
// Browser history bypasses uni.navigateBack; guard only when it would leave this page.
type Route = { path: string }
type PlansRouter = { beforeEach: (guard: (to: Route, from: Route) => boolean | Promise<boolean>) => () => void }
let removeGuard: (() => void) | undefined
function beforeUnload(event: BeforeUnloadEvent) {
  if (!workspace.value?.hasUnsaved()) return
  event.preventDefault()
  event.returnValue = ''
}
onMounted(() => {
  const router = (getApp() as unknown as { $router?: PlansRouter }).$router
  removeGuard = router?.beforeEach((to, from) => {
    if (from.path !== '/pages/health-plans/index' || to.path === from.path || to.path === '/pages/privacy/index') return true
    return workspace.value?.confirmLeave() ?? true
  })
  window.addEventListener('beforeunload', beforeUnload)
})
onUnmounted(() => {
  removeGuard?.()
  window.removeEventListener('beforeunload', beforeUnload)
})
// #endif

// #ifdef MP-WEIXIN
// WeChat handles native Back outside the workspace navigation handlers.
watch(() => workspace.value?.hasUnsaved() ?? false, (dirty) => {
  if (dirty) uni.enableAlertBeforeUnload?.({ message: '放弃未保存的修改？' })
  else uni.disableAlertBeforeUnload?.()
}, { flush: 'sync' })
// #endif
</script>
