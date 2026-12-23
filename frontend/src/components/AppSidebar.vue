<template>
  <aside id="primary-sidebar" class="sidebar" :class="{ collapsed }" aria-label="系统侧边栏">
    <div v-if="!collapsed" class="brand" title="增材制造自适应调控与智能运维平台 v1.0">
      <div class="brand-copy">
        <strong>增材制造自适应调控<br />与智能运维平台</strong>
        <span>v1.0</span>
      </div>
    </div>

    <div class="workspace-context">
      <el-tooltip content="切换设备类型" placement="right" :disabled="!collapsed">
        <button class="workspace-switch" aria-label="切换设备类型" @click="switchWorkspace">
          <span class="workspace-code">{{ deviceType.toUpperCase() }}</span>
          <span v-if="!collapsed" class="workspace-label">设备工作区</span>
          <span v-if="!collapsed" class="switch-label">切换</span>
        </button>
      </el-tooltip>
      <div v-if="!collapsed" class="device-context" :title="contextName">
        <span class="context-label">{{ isDevicePage ? '当前设备' : '当前位置' }}</span>
        <span class="context-value">{{ contextName }}</span>
      </div>
    </div>

    <!-- 已选设备的功能支持直达；首次进入设备功能需选择设备。 -->
    <nav class="nav-menu" aria-label="主导航">
        <el-tooltip v-for="item in navItems" :key="item.key" :content="item.name" placement="right" :disabled="!collapsed">
          <a
            :href="router.resolve(item.path).href"
            class="nav-item"
            :class="{ active: isActive(item) }"
            :aria-label="item.name"
            :aria-current="isActive(item) ? 'page' : undefined"
            @click="handleNavigation($event, item)"
          >
            <span>{{ collapsed ? item.shortName : item.name }}</span>
          </a>
        </el-tooltip>
    </nav>

    <el-dialog
      v-model="devicePickerVisible"
      :title="pickerItem ? `选择设备 · ${pickerItem.name}` : '选择设备'"
      width="min(480px, calc(100vw - 32px))"
      append-to-body
    >
      <div v-if="slmDevices.loading" class="device-picker-hint">正在加载设备...</div>
      <div v-else-if="slmDevices.lastLoadError && !slmDevices.devices.length" class="device-picker-hint">
        设备列表加载失败，请返回设备总览并重试。
      </div>
      <div v-else-if="!slmDevices.devices.length" class="device-picker-hint">
        当前没有可选设备，请先在设备总览导入设备。
      </div>
      <div v-else class="device-picker-list">
        <button
          v-for="device in slmDevices.devices"
          :key="device.id"
          type="button"
          class="device-picker-option"
          :aria-label="`进入${device.name}`"
          @click="openPickedDevice(device.id)"
        >
          <strong>{{ device.name }}</strong>
          <span>{{ [device.owner, device.replayCase ? '历史回放' : '设备档案', device.serial].filter(Boolean).join(' · ') }}</span>
        </button>
      </div>
    </el-dialog>

    <div class="sidebar-footer">
      <el-tooltip content="系统设置" placement="right" :disabled="!collapsed">
        <router-link
          :to="settingsLink"
          class="nav-item"
          :class="{ active: route.path === settingsPath }"
          :aria-current="route.path === settingsPath ? 'page' : undefined"
          aria-label="系统设置"
          @click="$emit('navigate')"
        >
          <span>{{ collapsed ? '设置' : '系统设置' }}</span>
        </router-link>
      </el-tooltip>
      <!-- 此状态只描述数据通道，不代表设备在线或正在运行。 -->
      <div class="connection-status" role="status" :title="connectionText" :aria-label="connectionText">
        <span class="status-dot" :class="{ connected }" aria-hidden="true"></span>
        <template v-if="!collapsed">
          <span>数据通道</span>
          <span class="connection-value">{{ connected ? '已连接' : '未连接' }}</span>
        </template>
      </div>
    </div>
  </aside>
</template>

<script setup>
import { slmTabs, slmTab } from '../utils/slmNavigation'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSlmDeviceStore } from '../stores/slmDevices'
import { useSlsDeviceStore } from '../stores/slsDevices'

const props = defineProps({
  collapsed: { type: Boolean, default: false },
  connected: { type: Boolean, default: false }
})
const emit = defineEmits(['navigate'])
const route = useRoute()
const router = useRouter()
const slmDevices = useSlmDeviceStore()
const slsDevices = useSlsDeviceStore()
const deviceType = computed(() => String(route.meta.device || ''))
const isDevicePage = computed(() => route.path.startsWith(`/${deviceType.value}/device`))
const devices = computed(() => deviceType.value === 'slm' ? slmDevices : slsDevices)

// 路由参数优先，设备群和设置页的入口沿用上次选中的设备。
const selectedId = computed(() => {
  if (isDevicePage.value && route.params.deviceId) return String(route.params.deviceId)
  if (typeof route.query.device === 'string') return route.query.device
  return localStorage.getItem(`${deviceType.value}SelectedDeviceId`) || ''
})
const contextName = computed(() => {
  if (!isDevicePage.value) return route.path === settingsPath.value ? '系统设置' : '设备总览'
  const device = devices.value.getDeviceById(selectedId.value)
  return device?.name || selectedId.value || '尚未选择设备'
})
const settingsPath = computed(() => `/${deviceType.value}/settings`)
const settingsLink = computed(() => deviceType.value === 'slm' && selectedId.value
  ? { path: settingsPath.value, query: { device: selectedId.value } } : settingsPath.value)
const devicePath = (tab, id = selectedId.value) => {
  const suffix = id ? `/${encodeURIComponent(id)}` : ''
  return `/${deviceType.value}/device${suffix}?tab=${tab}`
}
// 导航采用单层平铺结构，收起后以短名称显示，避免引入额外分类层级。
const navItems = computed(() => {
  const items = [{ key: 'fleet', name: '设备总览', shortName: '总览', path: `/${deviceType.value}/dashboard` }]
  if (deviceType.value === 'slm') {
    items.push(...slmTabs.map(item => ({ ...item, name: item.label, path: devicePath(item.key), tab: item.key })))
  } else {
    items.push({ key: 'device', name: '设备状态监测', shortName: '监测', path: devicePath('status') })
  }
  return items
})
const isActive = (item) => {
  if (item.tab) return isDevicePage.value && slmTab(route.query.tab).key === item.tab
  if (item.key === 'device') return isDevicePage.value
  return route.path === item.path
}
const devicePickerVisible = ref(false)
const pickerItem = ref(null)

// 设备功能页必需有实际设备编号；在总览首次点击时先选择设备。
// 已选设备仍使用原有直达链接，避免路由用空编号重定向回总览。
const handleNavigation = async (event, item) => {
  const missingDevice = !selectedId.value ||
    (slmDevices.devices.length > 0 && !slmDevices.getDeviceById(selectedId.value))
  if (deviceType.value === 'slm' && item.tab && !isDevicePage.value && missingDevice) {
    event.preventDefault()
    pickerItem.value = item
    devicePickerVisible.value = true
    if (!slmDevices.devices.length && !slmDevices.loading) {
      try {
        await slmDevices.loadDevicesFromBackend()
      } catch {
        // Store records the error for display in the picker.
      }
    }
    return
  }
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return
  event.preventDefault()
  emit('navigate')
  return router.push(deviceType.value === 'slm' && item.tab ? devicePath(item.tab) : item.path)
}
const openPickedDevice = (id) => {
  if (!pickerItem.value || !slmDevices.getDeviceById(id)) return
  const destination = devicePath(pickerItem.value.tab, id)
  localStorage.setItem('slmSelectedDeviceId', id)
  devicePickerVisible.value = false
  emit('navigate')
  return router.push(destination)
}
const connectionText = computed(() => `WebSocket 数据通道${props.connected ? '已连接' : '未连接'}；不代表设备运行状态`)
const switchWorkspace = () => {
  localStorage.removeItem('deviceType')
  router.push('/')
}
</script>

<style scoped>
/* 参照设备总览展示图：深蓝底色、纯文字导航、通栏选中背景与金色定位条。
 * 配色限定在侧边栏内，避免影响论文展示页和首页。 */
.sidebar, .sidebar *, .sidebar *::before { box-sizing: border-box; }
.sidebar {
  --am-nav-bg: #1d3557;
  --am-nav-bg-active: #2e4d75;
  --am-nav-hover: #264264;
  --am-nav-text: #dbe4f0;
  --am-nav-text-2: #a6b8cf;
  --am-nav-line: rgba(219, 228, 240, 0.15);
  --sidebar-marker: #f4b942;
  width: 224px;
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--am-nav-bg);
  color: var(--am-nav-text);
  border-right: 1px solid var(--am-nav-line);
  transition: width 160ms ease;
}
.sidebar.collapsed { width: 64px; }
.brand { min-height: 122px; padding: 22px 12px 18px; border-bottom: 1px solid var(--am-nav-line); }
.brand-copy { display: flex; flex-direction: column; align-items: center; gap: 10px; text-align: center; white-space: nowrap; }
.brand-copy strong { font-size: 16px; line-height: 1.6; font-weight: 600; color: #f0f4f8; }
.brand-copy span { padding: 2px 8px; border: 1px solid #9f8038; border-radius: 8px; font-size: 12px; line-height: 1.4; color: var(--sidebar-marker); letter-spacing: 0.4px; }
.workspace-context { padding: 12px 18px 14px; border-bottom: 1px solid var(--am-nav-line); }
.workspace-switch { width: 100%; display: flex; align-items: center; gap: 8px; min-height: 32px; padding: 4px 6px; border: 1px solid var(--am-nav-line); border-radius: 2px; background: transparent; color: inherit; cursor: pointer; font: inherit; }
.workspace-switch:hover { background: var(--am-nav-hover); }
.workspace-code { font-size: 12px; font-weight: 600; letter-spacing: 0.8px; color: #e2eaf2; }
.workspace-label { font-size: 12px; color: var(--am-nav-text-2); }
.switch-label { margin-left: auto; font-size: 11px; color: var(--am-nav-text-2); }
.device-context { margin: 12px 6px 0; display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.context-label { font-size: 11px; color: var(--am-nav-text-2); }
.context-value { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; }
.nav-menu { flex: 1; min-height: 0; overflow-y: auto; padding: 8px 0; }
.nav-item { position: relative; display: flex; align-items: center; min-height: 48px; margin: 0; padding: 12px 24px; border-radius: 0; text-decoration: none; color: var(--am-nav-text); font-size: 15px; line-height: 1.6; white-space: nowrap; transition: background 120ms ease; }
.nav-item:hover { background: var(--am-nav-hover); color: #fff; }
.nav-item.active { background: var(--am-nav-bg-active); color: #fff; font-weight: 600; }
.nav-item.active::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 4px; background: var(--sidebar-marker); }
.nav-item:focus-visible, .workspace-switch:focus-visible { outline: 2px solid #a8c9e8; outline-offset: -2px; }
.device-picker-list { display: grid; gap: 8px; max-height: 55vh; overflow-y: auto; }
.device-picker-option { display: flex; flex-direction: column; gap: 4px; text-align: left; width: 100%; padding: 12px 14px; border: 1px solid var(--el-border-color); border-radius: 4px; background: var(--el-bg-color); color: var(--el-text-color-primary); font: inherit; cursor: pointer; }
.device-picker-option:hover, .device-picker-option:focus-visible { border-color: var(--el-color-primary); background: var(--el-fill-color-light); }
.device-picker-option span, .device-picker-hint { color: var(--el-text-color-secondary); font-size: 13px; }
.sidebar-footer { padding: 4px 0; border-top: 1px solid var(--am-nav-line); }
.connection-status { display: flex; align-items: center; gap: 8px; padding: 12px 24px; font-size: 11px; color: var(--am-nav-text-2); }
.connection-value { margin-left: auto; }
.status-dot { width: 6px; height: 6px; flex: none; border-radius: 50%; background: #9aabbc; }
.status-dot.connected { background: #79b49b; }
.collapsed .workspace-context { padding: 12px 8px; }
.collapsed .workspace-switch { justify-content: center; padding: 4px 0; }
.collapsed .nav-item { justify-content: center; padding: 10px 0; font-size: 12px; }
.collapsed .connection-status { justify-content: center; }
@media (max-width: 767px) {
  .sidebar { position: fixed; inset: 0 auto 0 0; z-index: 1000; width: 224px; }
  .sidebar.collapsed { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  .sidebar, .nav-item { transition: none; }
}
</style>
