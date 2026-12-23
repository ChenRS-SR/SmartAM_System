<template>
  <section class="manual-panel" aria-label="手动调控">
    <header class="manual-header">
      <h2>手动调控</h2>
      <span class="connection-state" :class="{ connected: connected }">
        <i></i>{{ connectionLabel }}
      </span>
    </header>
    <div class="manual-grid">
      <section class="parameter-pane" aria-label="打印参数修改">
        <div class="pane-heading">
          <h3>打印参数修改</h3>
          <button type="button" class="secondary-button" :disabled="validationOnly || busy || !config?.bound" @click="readParts">
            {{ reading ? '读取中…' : '读取上位机参数' }}
          </button>
        </div>
        <label class="part-select">
          <span>打印零件</span>
          <select v-model="partId" :disabled="validationOnly || busy || !connected" @change="selectPart">
            <option value="">请选择打印零件</option>
            <option v-for="part in parts" :key="part.part_id" :value="part.part_id">
              {{ part.name || '零件 ' + part.part_id }}（{{ part.part_id }}）
            </option>
          </select>
        </label>
        <form class="parameter-form" @submit.prevent="sendParameters">
          <div class="parameter-head"><span>工艺参数</span><span>当前值</span><span>设定值</span></div>
          <div v-for="field in fields" :key="field.key" class="parameter-row">
            <label :for="'manual-' + field.key">{{ field.label }} <small>{{ field.unit }}</small></label>
            <span class="current-value">{{ current[field.key] ?? '—' }}</span>
            <input
              :id="'manual-' + field.key"
              v-model.number="draft[field.key]"
              :aria-label="field.label"
              type="number"
              :min="field.key === 'powder_amount' ? 0 : config?.safe_ranges?.[field.key]?.min"
              :max="config?.safe_ranges?.[field.key]?.max"
              :step="field.step"
              :placeholder="field.key === 'powder_amount' ? '请输入铺粉量' : '请输入设定值'"
              :disabled="validationOnly || busy"
            />
          </div>
          <div class="parameter-row unavailable-row">
            <span>层间等待时间 <small>s</small></span>
            <span class="current-value">—</span>
            <span class="unsupported-value">接口暂未提供</span>
          </div>
          <p class="parameter-note">铺粉量留空时仅发送填充参数。</p>
          <button type="submit" class="primary-button" :disabled="!canSend">
            {{ sending ? '发送中…' : '发送参数' }}
          </button>
        </form>
      </section>
      <section class="action-pane" aria-label="打印操作">
        <div class="pane-heading"><h3>打印操作</h3></div>
        <div class="action-list">
          <div v-for="action in actions" :key="action.key" class="action-row">
            <button
              type="button"
              :class="['action-button', action.key === 'stop' && 'stop-button']"
              :disabled="!simulationEnabled || busy"
              @click="emit('simulate', action.key)"
            >
              {{ pendingStrategy === action.key ? '方案提交中…' : action.label }}
            </button>
            <span>{{ action.description }}</span>
          </div>
        </div>
        <p v-if="replay" class="action-note">历史回放：可模拟区域调控方案。</p>
        <p v-else class="action-note">打印操作的上位机指令接口待现场确认。</p>
      </section>
    </div>
    <p v-if="message" class="manual-message" :class="{ error: messageError }" role="status">{{ message }}</p>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessageBox } from 'element-plus'

const props = defineProps({
  deviceId: { type: String, required: true },
  replay: { type: Boolean, default: false },
  validationOnly: { type: Boolean, default: false },
  simulationEnabled: { type: Boolean, default: false },
  pendingStrategy: { type: String, default: '' }
})
const emit = defineEmits(['simulate', 'control-event'])
const fields = [
  { key: 'fill_power', label: '激光功率', unit: 'W', step: 'any' },
  { key: 'fill_speed', label: '扫描速度', unit: 'mm/s', step: 'any' },
  { key: 'scan_spacing', label: '扫描间距', unit: 'mm', step: 'any' },
  { key: 'powder_amount', label: '铺粉量', unit: '', step: 'any' }
]
const recipeKeys = fields.slice(0, 3).map(field => field.key)
const actions = [
  { key: 'remelt', label: '重熔', description: '当前层重新扫描' },
  { key: 'recoat', label: '重铺粉', description: '当前层重新铺粉' },
  { key: 'stop', label: '停机调整', description: '暂停打印后调整工艺' }
]
const config = ref(null)
const parts = ref([])
const powderAmount = ref(null)
const partId = ref('')
const current = ref({})
const draft = ref({})
const reading = ref(false)
const sending = ref(false)
const connected = ref(false)
const needsRead = ref(false)
const message = ref('')
const messageError = ref(false)
const busy = computed(() => reading.value || sending.value)
const connectionLabel = computed(() => {
  if (props.validationOnly) return '历史验证回放'
  if (!config.value) return messageError.value ? '通信配置不可用' : '正在读取通信配置'
  if (!config.value.bound) return props.replay ? '历史回放' : '未绑定现场上位机'
  return connected.value ? '上位机参数已读取' : '等待连接上位机'
})
const validNumber = value => typeof value === 'number' && Number.isFinite(value) && value > 0
const selectedPart = computed(() => parts.value.find(part => part.part_id === partId.value))
const canSend = computed(() => {
  if (props.validationOnly || !config.value?.bound || !connected.value || !selectedPart.value || busy.value || needsRead.value) return false
  const validRecipe = recipeKeys.every(key => {
    const value = draft.value[key]
    const range = config.value.safe_ranges?.[key]
    return validNumber(current.value[key]) && validNumber(value) &&
      (!range || (value >= range.min && value <= range.max))
  })
  const dose = draft.value.powder_amount
  const hasDose = dose !== '' && dose !== undefined && dose !== null
  return validRecipe && (!hasDose || validNumber(dose)) &&
    (hasDose || recipeKeys.some(key => draft.value[key] !== current.value[key]))
})
const base = '/api/slm/control/manual'
const query = () => new URLSearchParams({ device_id: props.deviceId })
function setMessage(text, error = false) {
  message.value = text
  messageError.value = error
}
async function request(path, options) {
  const response = await fetch(base + path, options)
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败，请检查参数')
  return data
}
onMounted(async () => {
  try {
    config.value = await request('/config?' + query())
  } catch (error) {
    setMessage('通信配置读取失败：' + error.message, true)
  }
})
function selectPart() {
  const part = selectedPart.value
  current.value = {}
  draft.value = {}
  if (powderAmount.value !== null) current.value.powder_amount = powderAmount.value
  if (!part) return
  for (const field of fields) {
    if (field.key === 'powder_amount' && powderAmount.value !== null) continue
    const value = Number(part[field.key])
    if (part[field.key] !== null && part[field.key] !== undefined && validNumber(value)) {
      current.value[field.key] = value
      // The device-level powder amount is optional and must be explicitly entered.
      if (field.key !== 'powder_amount') draft.value[field.key] = value
    }
  }
}
async function readParts() {
  if (props.validationOnly) return
  reading.value = true
  connected.value = false
  try {
    const data = await request('/parts?' + query())
    parts.value = data.parts || []
    powderAmount.value = typeof data.powder_amount === 'number' ? data.powder_amount : null
    if (!parts.value.some(part => part.part_id === partId.value)) partId.value = parts.value[0]?.part_id ?? ''
    selectPart()
    connected.value = true
    needsRead.value = false
    setMessage(parts.value.length ? '已读取真实零件参数。' : '上位机当前未返回打印零件。')
  } catch (error) {
    parts.value = []
    powderAmount.value = null
    partId.value = ''
    selectPart()
    setMessage(error.message, true)
  } finally {
    reading.value = false
  }
}
async function sendParameters() {
  if (!canSend.value) return
  const recipe = Object.fromEntries(recipeKeys.map(key => [key, draft.value[key]]))
  const expected = Object.fromEntries(recipeKeys.map(key => [key, current.value[key]]))
  const dose = draft.value.powder_amount
  const payload = { device_id: props.deviceId, part_id: partId.value, expected, ...recipe }
  if (validNumber(dose)) payload.powder_amount = dose
  sending.value = true
  try {
    await ElMessageBox.confirm(
      `确认向 ${config.value.api_base_url} 的零件 ${selectedPart.value.name || partId.value}（${partId.value}）发送：功率 ${recipe.fill_power} W，扫描速度 ${recipe.fill_speed} mm/s，扫描间距 ${recipe.scan_spacing} mm${validNumber(dose) ? '，铺粉量 ' + dose : ''}？`,
      '确认真实参数下发',
      { confirmButtonText: '确认发送', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    sending.value = false
    return
  }
  const event = {
    id: globalThis.crypto?.randomUUID?.() || String(Date.now()),
    time: new Date().toISOString(),
    partId: payload.part_id,
    partName: selectedPart.value.name || '零件',
    parameterText: '功率 ' + recipe.fill_power + ' W · 速度 ' + recipe.fill_speed + ' mm/s · 间距 ' + recipe.scan_spacing + ' mm' + (validNumber(dose) ? ' · 铺粉量 ' + dose : ''),
    status: '调控中 · 正在发送',
    detail: '操作员已确认发送'
  }
  emit('control-event', event)
  try {
    const result = await request('/parameters', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
    setMessage(result.message, !result.ok)
    emit('control-event', { ...event, status: result.ok ? '参数已受理 · 等待复检' : '发送异常 · 待核对', detail: result.message })
  } catch (error) {
    setMessage(error.message, true)
    emit('control-event', { ...event, status: '发送结果待核对', detail: error.message })
  } finally {
    // Requests can be accepted for a future layer; refresh before another write.
    needsRead.value = true
    sending.value = false
  }
}
</script>

<style scoped>
.manual-panel { border: 1px solid var(--am-card-border); border-radius: 4px; background: var(--am-card-bg); margin-bottom: 16px; overflow: hidden; min-width: 0; }
.manual-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 18px; border-bottom: 1px solid var(--am-card-border); background: var(--am-card-bg-2); }
h2, h3 { margin: 0; font-size: 16px; color: var(--am-text); }
.connection-state { color: var(--am-text-2); font-size: 12px; display: flex; align-items: center; gap: 7px; }
.connection-state i { width: 7px; height: 7px; border-radius: 50%; background: var(--am-text-2); }
.connection-state.connected i { background: #39866b; }
.manual-grid { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(250px, 1fr); gap: 20px; padding: 18px; }
.parameter-pane, .action-pane { border: 1px solid var(--am-card-border); border-radius: 3px; padding: 18px; min-width: 0; }
.pane-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 16px; }
.parameter-form { display: grid; gap: 11px; }
.part-select, .parameter-row, .parameter-head { display: grid; grid-template-columns: minmax(115px, 1.15fr) minmax(60px, .6fr) minmax(100px, 1fr); gap: 12px; align-items: center; }
.part-select { margin-bottom: 18px; color: var(--am-text-2); font-size: 13px; }
.part-select select { grid-column: 2 / -1; }
.parameter-head { font-size: 12px; color: var(--am-text-2); border-bottom: 1px solid var(--am-card-border); padding-bottom: 8px; }
.parameter-row { font-size: 14px; color: var(--am-text); }
.parameter-row small { font-size: 11px; color: var(--am-text-2); white-space: nowrap; }
.current-value { font-variant-numeric: tabular-nums; color: var(--am-text-2); }
.parameter-row input, .part-select select { min-width: 0; width: 100%; box-sizing: border-box; padding: 8px 10px; border: 1px solid var(--am-card-border); background: var(--am-card-bg-2); color: var(--am-text); border-radius: 3px; font: inherit; }
.parameter-row input:focus, .part-select select:focus { outline: 1px solid var(--am-accent); border-color: var(--am-accent); }
.unavailable-row { font-size: 13px; color: var(--am-text-2); }
.unsupported-value { font-size: 12px; }
.parameter-note, .action-note { margin: 3px 0; font-size: 12px; color: var(--am-text-2); line-height: 1.6; }
.primary-button, .secondary-button, .action-button { font: inherit; font-size: 14px; cursor: pointer; border: 1px solid var(--am-card-border); border-radius: 4px; padding: 10px 14px; }
.primary-button { color: white; background: var(--am-accent); border-color: var(--am-accent); width: 100%; }
.secondary-button { color: var(--am-text); background: var(--am-card-bg); padding: 6px 12px; font-size: 12px; }
.action-list { display: flex; flex-direction: column; gap: 16px; }
.action-row { display: flex; flex-direction: column; gap: 5px; }
.action-row span { color: var(--am-text-2); font-size: 12px; }
.action-button { width: 100%; height: 42px; background: var(--am-card-bg-2); color: var(--am-text); text-align: center; font-weight: 600; }
.action-button.stop-button:not(:disabled) { color: var(--am-danger); border-color: var(--am-danger); }
button:disabled { cursor: not-allowed; opacity: .62; }
.action-note { margin-top: 18px; padding-top: 12px; border-top: 1px solid var(--am-card-border); }
.manual-message { margin: 0; padding: 10px 18px; border-top: 1px solid var(--am-card-border); font-size: 13px; color: var(--am-accent); }
.manual-message.error { color: var(--am-danger); }
@media (max-width: 900px) { .manual-grid { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 440px) { .manual-grid, .parameter-pane, .action-pane { padding: 10px; } .parameter-row, .parameter-head, .part-select { grid-template-columns: minmax(90px, 1fr) minmax(40px, .5fr) minmax(80px, 1fr); gap: 6px; } }
</style>
