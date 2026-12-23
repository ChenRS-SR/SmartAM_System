<template>
  <el-dialog :model-value="modelValue" title="CH1 / CH2 实时图像标定" width="min(1400px, 97vw)" :append-to-body="true" @update:model-value="$emit('update:modelValue', $event)">
    <p class="calibration-note">保持相机和打印区域位置固定，按左上、右上、右下、左下顺序，在两个视角分别选取同一有效打印区域的四个点。红外保留完整视野。</p>
    <div v-if="sample" class="calibration-grid">
      <section v-for="channel in channels" :key="channel.key" class="calibration-card">
        <header><strong>{{ channel.name }}</strong><span>{{ points[channel.key].length }}/4 {{ points[channel.key].length < 4 ? '下一点：' + names[points[channel.key].length] : '已选完' }}</span></header>
        <div class="click-image">
          <img :src="sample.channels[channel.key].url" :alt="channel.name + '标定原图'" @click="pickPoint($event, channel.key)" />
          <span v-for="(point, i) in points[channel.key]" :key="i" class="marker" :style="markerStyle(point,channel.key)">{{ i + 1 }}</span>
        </div>
        <div class="channel-actions">
          <button type="button" class="calibration-button" :disabled="!points[channel.key].length" @click="points[channel.key].pop()">撤销</button>
          <button type="button" class="calibration-button" :disabled="!points[channel.key].length" @click="points[channel.key] = []">清空</button>
        </div>
      </section>
    </div>
    <div v-else class="calibration-loading">{{ loading ? '正在冻结两路实时图像…' : '请重新取图' }}</div>
    <div v-if="applied" class="calibration-grid corrected-grid">
      <section v-for="channel in channels" :key="'corrected-'+channel.key" class="calibration-card">
        <header><strong>{{ channel.name }} · 矫正后</strong></header>
        <img class="corrected-image" :src="session.capturePreviewUrl(channel.key, 'corrected', revision)" :alt="channel.name + '矫正结果'" />
      </section>
    </div>
    <p v-if="message" :class="['calibration-message', { error: hasError }]" role="status">{{ message }}</p>
    <template #footer>
      <div class="calibration-footer">
        <button class="calibration-button" :disabled="loading || applying" @click="freeze">重新取图</button>
        <button class="calibration-button" :disabled="!applied || applying" @click="download">下载标定 JSON</button>
        <button class="calibration-button primary-calibration" :disabled="!complete || applying" @click="apply">{{ applying ? '应用中…' : '保存并应用' }}</button>
        <button class="calibration-button" @click="$emit('update:modelValue', false)">关闭</button>
      </div>
    </template>
  </el-dialog>
</template>
<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ElDialog } from 'element-plus'

const props = defineProps({ modelValue: Boolean, session: { type: Object, required: true } })
const emit = defineEmits(['update:modelValue', 'applied'])
const channels = [{ key: 'CH1', name: 'CH1 主视角' }, { key: 'CH2', name: 'CH2 副视角' }]
const names = ['左上', '右上', '右下', '左下']
const sample = ref(null)
const points = reactive({ CH1: [], CH2: [] })
const loading = ref(false)
const applying = ref(false)
const applied = ref(false)
const message = ref('')
const hasError = ref(false)
const revision = ref(Date.now())
const complete = computed(() => sample.value && channels.every(ch => points[ch.key].length === 4))

async function freeze() {
  loading.value = true
  sample.value = null
  points.CH1 = []
  points.CH2 = []
  applied.value = false
  message.value = ''
  hasError.value = false
  try { sample.value = await props.session.freezeCalibrationFrames() }
  catch (error) { message.value = error.message; hasError.value = true }
  finally { loading.value = false }
}
watch(() => props.modelValue, open => { if (open) freeze() })
watch(() => [points.CH1.length, points.CH2.length], () => { applied.value = false })

function pickPoint(event, key) {
  if (!sample.value || points[key].length === 4) return
  const rect = event.currentTarget.getBoundingClientRect()
  const [width, height] = sample.value.channels[key].size
  const x = Math.max(0, Math.min(width - 1, Math.round((event.clientX - rect.left) * width / rect.width)))
  const y = Math.max(0, Math.min(height - 1, Math.round((event.clientY - rect.top) * height / rect.height)))
  points[key].push([x, y])
}
function markerStyle(point, key) {
  const [width, height] = sample.value.channels[key].size
  return { left: point[0] / width * 100 + '%', top: point[1] / height * 100 + '%' }
}
function document() {
  return { version: 1, output: [800, 600], ir_mode: 'fit', channels: Object.fromEntries(channels.map(({ key }) =>
    [key, { size: sample.value.channels[key].size, points: points[key].map(point => [...point]) }])) }
}
async function apply() {
  if (!complete.value) return
  applying.value = true
  hasError.value = false
  try {
    await props.session.applyLiveCalibration(document())
    applied.value = true
    revision.value = Date.now()
    message.value = '标定已应用，后续采集将实时进行图像矫正与识别。'
    emit('applied')
  } catch (error) { message.value = error.message; hasError.value = true }
  finally { applying.value = false }
}
function download() {
  if (!complete.value) return
  const url = URL.createObjectURL(new Blob([JSON.stringify(document(), null, 2)], { type: 'application/json' }))
  const link = window.document.createElement('a')
  link.href = url
  link.download = 'calibration_points.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>
<style scoped>
.calibration-note { color: var(--am-text-2); font-size: 14px; line-height: 1.5; margin: 0 0 12px; }
.calibration-grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 12px; }
.calibration-card { min-width: 0; border: 1px solid var(--am-card-border); background: var(--am-card-bg-2); border-radius: 4px; overflow: hidden; }
.calibration-card header { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 6px; padding: 9px 12px; color: var(--am-text); }
.calibration-card header span { font-size: 13px; color: var(--am-accent); }
.click-image { position: relative; line-height: 0; }
.click-image img { display:block; width:100%; height:auto; cursor:crosshair; }
.marker { position:absolute; transform:translate(-50%,-50%); border:2px solid white; border-radius:50%; background:#e86139; color:white; width:24px; height:24px; display:grid; place-items:center; line-height:1; font-size:13px; font-weight:600; pointer-events:none; }
.channel-actions, .calibration-footer { display:flex; justify-content:flex-end; gap:8px; flex-wrap:wrap; padding:8px; }
.calibration-button { min-height:34px; padding:6px 12px; border:1px solid var(--am-card-border); border-radius:4px; cursor:pointer; background:var(--am-card-bg); color:var(--am-text); font:inherit; font-size:13px; }
.calibration-button:disabled { opacity:.5; cursor:not-allowed; }
.primary-calibration { background:var(--am-accent); color:white; border-color:var(--am-accent); }
.calibration-loading { padding:32px; text-align:center; color:var(--am-text-2); }
.calibration-message { color:var(--am-accent); font-size:13px; }
.calibration-message.error { color:var(--am-danger); }
.corrected-grid { margin-top:14px; }
.corrected-image { display:block; width:100%; height:auto; }
@media(max-width:600px) { .calibration-grid { grid-template-columns:minmax(0,1fr); } }
</style>
