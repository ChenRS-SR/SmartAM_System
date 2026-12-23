<template>
  <section class="capture-toolbar" aria-label="图像与采集控制">
    <div class="toolbar-line">
      <div class="toolbar-group">
        <strong>数据接入</strong>
        <button v-if="session.canLiveCapture" type="button" class="btn compact" :class="{ primary: !isLive }" :disabled="busy || live?.connected" @click="selectSource('history')">历史回放</button>
        <button v-if="session.canLiveCapture" type="button" class="btn compact" :class="{ primary: isLive }" :disabled="busy" @click="selectSource('live')">实时采集</button>
        <template v-if="!isLive && session.imageDemo">
          <label v-if="session.imageDemo.datasets?.length > 1">回放数据
            <select class="sel compact-select" :value="session.imageDemo.dataset" :disabled="session.imageDemoLoading" @change="session.selectImageDataset($event.target.value)">
              <option v-for="dataset in session.imageDemo.datasets" :key="dataset.id" :value="dataset.id">{{ dataset.name }}</option>
            </select>
          </label>
          <button type="button" class="btn compact" @click="session.toggleImageReplay()">{{ session.imageDemo.playing ? '暂停回放' : '开始回放' }}</button>
          <button v-if="session.imageDemo.validation" type="button" class="btn compact" @click="session.restartImageValidation()">从第一层开始</button>
          <label>成形层
            <select class="sel compact-select" aria-label="历史图像层号" :value="session.imageDemo.currentLayer" :disabled="session.imageDemo.validation && session.imageDemo.playing" @change="session.seekImageLayer(+$event.target.value)">
              <option v-for="row in session.imageDemo.layers" :key="row.layer" :value="row.layer">第 {{ row.layer }} 层</option>
            </select>
          </label>
        </template>
      </div>
      <div class="toolbar-group">
        <button type="button" class="btn compact" :class="{ primary: imageView === 'raw' }" @click="$emit('update:imageView', 'raw')">矫正前</button>
        <button type="button" class="btn compact" :class="{ primary: imageView === 'corrected' }" :disabled="!calibration?.available" @click="$emit('update:imageView', 'corrected')">矫正后</button>
        <button type="button" class="btn compact" :disabled="importing || (isLive && (!live?.connected || live?.running || live?.processing))" @click="fileInput?.click()">导入标定 JSON</button>
        <button v-if="isLive" type="button" class="btn compact" :disabled="!ready || live?.running || live?.pending" @click="calibrationDialog = true">实时选点标定</button>
        <input ref="fileInput" type="file" accept=".json,application/json" hidden @change="importCalibration" />
        <span class="calibration-status">{{ calibrationMessage || calibration?.source || '待导入标定' }}</span>
      </div>
    </div>
    <template v-if="isLive">
      <div class="toolbar-line live-line">
        <div class="toolbar-group">
          <button type="button" class="btn compact" :class="{ primary: !live?.connected }" :disabled="busy || live?.running" @click="live?.connected ? session.disconnectCapture() : session.connectCapture()">{{ busy ? '处理中…' : live?.connected ? '断开设备' : '连接设备' }}</button>
          <button type="button" class="btn compact primary" :disabled="busy || live?.running || live?.pending || !ready || (storage.save_data && !storage.save_dir)" @click="session.startCapture()">开始采集</button>
          <button type="button" class="btn compact" :disabled="busy || !live?.running" @click="session.stopCapture()">停止采集</button>
          <button type="button" class="btn compact" :disabled="!live?.connected" @click="previewDialog = true">实时预览</button>
          <span class="sensor-badge" :class="{ connected: live?.fresh?.[0] }">CH1</span>
          <span class="sensor-badge" :class="{ connected: live?.fresh?.[1] }">CH2</span>
          <span class="sensor-badge" :class="{ connected: live?.fresh?.[2] }">红外</span>
          <span class="sensor-badge" :class="{ connected: live?.vibration != null }">振动 {{ live?.vibration != null ? Number(live.vibration).toFixed(2) : '—' }}</span>
        </div>
        <span class="capture-state" :class="{ active: live?.running }">{{ live?.running ? (motionLabel[live.motionState] || '采集中') : live?.pending ? '正在完成图像处理' : live?.connected ? ready ? '已连接，待采集' : '等待设备数据' : '未连接' }}</span>
      </div>
      <div class="toolbar-line storage-line">
        <label class="save-check"><input v-model="storage.save_data" type="checkbox" :disabled="busy || live?.running" />保存采集数据</label>
        <input v-model="storage.save_dir" class="path-field" type="text" placeholder="请选择或输入本机保存目录" :disabled="!storage.save_data || busy || live?.running" />
        <button type="button" class="btn compact" :disabled="!storage.save_data || busy || live?.running" @click="openFolderPicker">选择目录</button>
        <span class="calibration-status" v-if="!storage.save_data">仅实时处理与内存对比</span>
        <span class="calibration-status" v-else>PNG、红外 NPZ、CSV</span>
      </div>
      <p v-if="live?.folder" class="capture-note">本次保存目录 {{ live.folder }}</p>
      <p v-if="!storage.save_data" class="capture-note">关闭保存时，识别及调控图像仍可实时显示。停止采集后仍可查看，开始新任务或关闭后端时释放临时图像。</p>
      <details class="hardware-settings" :open="!live?.connected">
        <summary>采集设备设置</summary>
        <div class="settings-grid">
          <label>CH1 相机索引<input v-model.number="config.rgb1" type="number" min="0" :disabled="locked" /></label>
          <label>CH2 相机索引<input v-model.number="config.rgb2" type="number" min="0" :disabled="locked" /></label>
          <label>红外相机<select v-model="config.thermal" :disabled="locked"><option>Optris</option><option>USB</option></select></label>
          <label v-if="config.thermal === 'USB'">红外相机索引<input v-model.number="config.ir_index" type="number" min="0" :disabled="locked" /></label>
          <label>振动传感器串口<input v-model="config.port" placeholder="COM3" :disabled="locked" /></label>
          <label>波特率<input v-model.number="config.baud" type="number" min="1" :disabled="locked" /></label>
          <label>振动阈值<input v-model.number="config.threshold" type="number" min="0.0001" step="0.01" :disabled="locked" /></label>
          <label>起始层号<input v-model.number="config.first_layer" type="number" min="0" :disabled="locked" /></label>
          <label v-if="config.thermal === 'Optris'" class="wide-field">PIX Connect SDK 路径<input v-model="config.optris_sdk_dir" placeholder="自动检测，也可手动输入" :disabled="locked" /></label>
          <label class="wide-field">打印后拍摄时机<select v-model="config.first_at_start" :disabled="locked"><option :value="true">第一次刮刀振动开始</option><option :value="false">第一次刮刀振动结束</option></select></label>
          <label>熔化后提前取帧 (ms)<input v-model.number="config.after_lookback_ms" type="number" min="0" max="1000" step="50" :disabled="busy || live?.running" /></label>
          <label>层间静止判定 (s)<input v-model.number="config.cycle_quiet_s" type="number" min="1.5" max="60" step="0.5" :disabled="busy || live?.running" /></label>
        </div>
      </details>
    </template>
    <p v-if="session.liveError || live?.error" class="capture-error" role="alert">{{ session.liveError || live.error }}</p>
    <el-dialog v-model="previewDialog" title="三通道实时预览" width="min(1200px, 96vw)" :append-to-body="true">
      <p class="capture-note">用于检查摄像头画面，预览图像不会计入成形层记录。</p>
      <div v-if="previewDialog" class="preview-grid">
        <div v-for="channel in previewChannels" :key="channel.key" class="preview-card">
          <strong>{{ channel.name }}</strong>
          <img :src="session.capturePreviewUrl(channel.key, imageView, previewRevision)" :alt="channel.name" />
        </div>
      </div>
      <template #footer>
        <button type="button" class="folder-button primary-folder" :disabled="!ready || live?.running || live?.pending" @click="previewDialog = false; calibrationDialog = true">根据当前预览选点标定</button>
      </template>
    </el-dialog>
    <LiveCalibrationDialog v-model="calibrationDialog" :session="session" @applied="calibrationApplied" />
    <el-dialog v-model="folderDialog" title="选择采集保存目录" width="min(640px, 94vw)" :append-to-body="true">
      <div class="folder-navigation">
        <button type="button" class="folder-button" :disabled="directory.parent === null || folderLoading" @click="browse(directory.parent)">上一级</button>
        <input v-model="directoryInput" placeholder="输入绝对目录" @keyup.enter="browse(directoryInput)" />
        <button type="button" class="folder-button" :disabled="folderLoading" @click="browse(directoryInput)">打开</button>
      </div>
      <div class="folder-list" aria-label="可选目录">
        <button v-for="item in directory.folders" :key="item.path" type="button" @click="browse(item.path)">{{ item.name }} <span>›</span></button>
        <p v-if="!directory.folders.length && !folderLoading">当前目录没有子文件夹</p>
        <p v-if="folderLoading">正在读取目录…</p>
      </div>
      <p v-if="folderError" class="capture-error">{{ folderError }}</p>
      <template #footer>
        <button type="button" class="folder-button" @click="folderDialog = false">取消</button>
        <button type="button" class="folder-button primary-folder" :disabled="!directory.path || folderLoading" @click="chooseFolder">使用当前目录</button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, ref, watch, onUnmounted } from 'vue'
import { ElDialog } from 'element-plus'
import LiveCalibrationDialog from './LiveCalibrationDialog.vue'

const props = defineProps({ session: { type: Object, required: true }, imageView: { type: String, required: true } })
const emit = defineEmits(['update:imageView'])
const isLive = computed(() => props.session.captureSource === 'live')
const live = computed(() => props.session.liveCapture)
const busy = computed(() => props.session.liveBusy || switching.value)
const config = computed(() => props.session.liveConfig)
const storage = computed(() => props.session.storageOptions)
const ready = computed(() => live.value?.fresh?.every(Boolean) && live.value?.vibration != null)
const locked = computed(() => busy.value || live.value?.connected)
const motionLabel = { waiting_quiet: '等待层间静止', idle: '等待刮刀首次运动', first_motion: '第一次刮刀运动',
  between_motions: '等待刮刀返回', second_motion: '第二次刮刀运动' }
const calibration = computed(() => isLive.value ? live.value?.calibration : props.session.imageDemo?.calibration)
const fileInput = ref(null)
const importing = ref(false)
const calibrationMessage = ref('')
const switching = ref(false)
const previewDialog = ref(false)
const calibrationDialog = ref(false)
const previewRevision = ref(Date.now())
const previewChannels = [
  { key: 'CH1', name: 'CH1 主视角' }, { key: 'CH2', name: 'CH2 副视角' }, { key: 'CH3', name: 'CH3 红外' }
]
let previewTimer
watch(previewDialog, open => {
  clearInterval(previewTimer)
  if (open) {
    previewRevision.value = Date.now()
    previewTimer = setInterval(() => { previewRevision.value = Date.now() }, 900)
  }
})
onUnmounted(() => clearInterval(previewTimer))
function calibrationApplied() {
  emit('update:imageView', 'corrected')
  calibrationMessage.value = '标定已应用'
}
watch(() => [isLive.value, calibration.value?.available], () => {
  if (!calibration.value?.available) emit('update:imageView', 'raw')
  calibrationMessage.value = ''
}, { immediate: true })

async function selectSource(source) {
  switching.value = true
  try { await props.session.selectCaptureSource(source) }
  finally { switching.value = false }
}

async function importCalibration(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  importing.value = true
  try {
    if (isLive.value) await props.session.importLiveCalibration(file)
    else await props.session.importImageCalibration(file)
    emit('update:imageView', 'corrected')
    calibrationMessage.value = '标定已应用'
  } catch (error) { calibrationMessage.value = error.message }
  finally { importing.value = false }
}

const folderDialog = ref(false)
const folderLoading = ref(false)
const folderError = ref('')
const directoryInput = ref('')
const directory = ref({ path: '', parent: null, folders: [] })
async function browse(path) {
  folderLoading.value = true
  folderError.value = ''
  try {
    directory.value = await props.session.captureDirectories(path)
    directoryInput.value = directory.value.path
  } catch (error) { folderError.value = error.message }
  finally { folderLoading.value = false }
}
async function openFolderPicker() {
  folderDialog.value = true
  await browse(storage.value.save_dir)
  if (folderError.value) await browse('')
}
function chooseFolder() {
  storage.value.save_dir = directory.value.path
  folderDialog.value = false
}
</script>

<style scoped>
.capture-toolbar { grid-column: 1 / -1; display: flex; flex-direction: column; gap: 9px; padding: 12px 14px; border: 1px solid var(--am-card-border); border-radius: 4px; background: var(--am-card-bg); min-width: 0; }
.toolbar-line, .toolbar-group { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.toolbar-line { justify-content: space-between; }
.toolbar-group strong { font-size: 15px; margin-right: 3px; }
.toolbar-group label { display: flex; align-items: center; gap: 5px; font-size: 13px; white-space: nowrap; }
.capture-toolbar .btn.compact, .folder-button { box-sizing: border-box; min-height: 34px; padding: 6px 11px; font-size: 14px; line-height: 1.4; border-radius: 4px; white-space: nowrap; }
.capture-toolbar .compact-select { min-width: 100px; min-height: 34px; height: 34px; font-size: 14px; }
.calibration-status, .capture-note { color: var(--am-text-2); font-size: 12px; line-height: 1.5; }
.capture-note { margin: 0; overflow-wrap: anywhere; }
.live-line, .storage-line { padding-top: 9px; border-top: 1px solid var(--am-card-border); }
.storage-line { justify-content: flex-start; }
.save-check { display: flex; align-items: center; gap: 6px; white-space: nowrap; font-size: 14px; }
.save-check input { accent-color: var(--am-accent); }
.path-field, .settings-grid input, .settings-grid select, .folder-navigation input { box-sizing: border-box; min-width: 0; padding: 7px 9px; border: 1px solid var(--am-card-border); border-radius: 3px; background: var(--am-card-bg-2); color: var(--am-text); font: inherit; font-size: 13px; }
.path-field { flex: 1 1 260px; }
.sensor-badge { color: var(--am-text-2); font-size: 12px; display: inline-flex; align-items: center; gap: 4px; }
.sensor-badge::before { content: ''; display: block; width: 7px; height: 7px; border-radius: 50%; background: var(--am-text-2); }
.sensor-badge.connected::before { background: #36936c; }
.capture-state { font-size: 13px; color: var(--am-text-2); font-weight: 600; }
.capture-state.active { color: #258260; }
.hardware-settings { border-top: 1px solid var(--am-card-border); padding-top: 8px; }
.hardware-settings summary { cursor: pointer; font-size: 13px; color: var(--am-accent); }
.settings-grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(150px,1fr)); gap: 9px; margin-top: 10px; }
.settings-grid label { display: flex; flex-direction: column; gap: 4px; min-width: 0; color: var(--am-text-2); font-size: 12px; }
.settings-grid .wide-field { grid-column: span 2; }
.capture-error { color: var(--am-danger); margin: 0; font-size: 13px; overflow-wrap: anywhere; }
.folder-navigation { display: flex; gap: 8px; align-items: center; margin-bottom: 12px; }
.folder-navigation input { flex: 1; min-width: 0; }
.folder-button { border: 1px solid var(--am-card-border); background: var(--am-card-bg); color: var(--am-text); cursor: pointer; margin-inline: 3px; }
.primary-folder { background: var(--am-accent); color: white; border-color: var(--am-accent); }
.folder-list { max-height: 300px; overflow: auto; border: 1px solid var(--am-card-border); border-radius: 4px; }
.folder-list button { display: flex; width: 100%; text-align: left; justify-content: space-between; padding: 10px; border: 0; border-bottom: 1px solid var(--am-card-border); background: var(--am-card-bg); color: var(--am-text); cursor: pointer; }
.folder-list p { color: var(--am-text-2); padding: 10px; }
.preview-grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(220px,1fr)); gap: 12px; margin-top: 12px; }
.preview-card { min-width: 0; border: 1px solid var(--am-card-border); border-radius: 4px; overflow: hidden; }
.preview-card strong { display: block; padding: 9px; color: var(--am-text); }
.preview-card img { display: block; width: 100%; aspect-ratio: 4/3; object-fit: contain; background: #17212c; }
button:disabled { opacity: .55; cursor: not-allowed; }
@media(max-width: 580px) { .settings-grid .wide-field { grid-column: 1 / -1; } .toolbar-group { flex: 1 1 100%; } }
</style>
