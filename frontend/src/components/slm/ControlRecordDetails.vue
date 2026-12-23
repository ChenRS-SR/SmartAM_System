<template>
  <section class="record-panel" aria-label="调控记录详情">
    <header class="record-header">
      <h2>调控记录详情</h2>
      <span class="source">{{ history.liveAvailable ? '现场实时采集 · 功率识别' : history.validationActive ? '真实样本拼接 · 调控验证回放' : history.replayAvailable ? '历史图像回放 · 功率识别' : '设备采集记录' }}</span>
      <span v-if="current" :class="['badge', current.kind]">第 {{ current.layer }} 层 · {{ current.status }}</span>
    </header>
    <div class="record-content">
      <section v-if="history.validationOptions.length > 1" class="operator-plan" aria-label="调控验证回放">
        <div class="operator-heading"><strong>调控验证回放</strong><span v-if="history.validationActive" :class="['badge', history.validationPlaying ? 'normal' : 'pending']">{{ history.validationPlaying ? '验证中' : history.validationFinished ? '回放结束' : '已暂停' }}</span></div>
        <div class="automatic-settings">
          <label>验证数据集
            <select :value="history.validationDataset" :disabled="history.validationLoading" @change="history.selectValidationDataset($event.target.value)">
              <option v-for="dataset in history.validationOptions" :key="dataset.id" :value="dataset.id">{{ dataset.name }}</option>
            </select>
          </label>
          <template v-if="history.validationActive">
            <button type="button" class="review-button" :disabled="history.validationLoading" @click="history.restartValidation()">从第一层开始验证</button>
            <button type="button" class="review-button secondary-review" :disabled="history.validationLoading" @click="history.toggleValidation()">{{ history.validationPlaying ? '暂停' : '继续回放' }}</button>
          </template>
        </div>
        <p v-if="history.validationError" class="automation-error">{{ history.validationError }}</p>
        <p v-if="history.validationActive">共10层 · 正常功率120 W。使用不同时间采集的真实图像拼接，验证调控与后续复检。</p>
        <template v-if="history.validationActive && displayedComparison">
          <p>回放调控指令 · 目标功率 {{ displayedComparison.targetPower }} W</p>
          <ol class="operator-steps"><li v-for="step in operatorSteps" :key="step">{{ step }}</li></ol>
          <span :class="['badge', displayedComparison.after ? 'normal' : 'review']">{{ displayedComparison.status }}</span>
        </template>
      </section>
      <div class="comparison-heading">
        <div>
          <h3>调控前后对比</h3>
          <p v-if="displayedComparison?.before">第 {{ displayedComparison.before.layer }} 层发现异常<span v-if="displayedComparison.after">，第 {{ displayedComparison.after.layer }} 层复检正常</span></p>
          <p v-else-if="candidate">第 {{ candidate.layer }} 层发现异常，等待调控复检。</p>
          <p v-else>等待缺陷识别结果，点击日志中的异常层查看图像。</p>
        </div>
        <span v-if="displayedComparison" :class="['badge', displayedComparison.after ? 'normal' : 'review']">{{ displayedComparison.status }}</span>
        <button v-if="history.replayAvailable && !history.validationActive" type="button" class="review-button" :disabled="!candidate?.image || !!comparison?.active" @click="history.startReview(candidate)">开始回放验证</button>
      </div>
      <section v-if="history.liveAvailable" class="operator-plan" aria-label="自动调控">
        <div class="operator-heading">
          <strong>自动调控</strong>
          <span :class="['badge', history.automation?.enabled ? 'normal' : 'pending']">{{ history.automation?.enabled ? '已启用' : '待启用' }}</span>
          <span v-if="displayedComparison" :class="['badge', displayedComparison.after ? 'normal' : 'review']">{{ displayedComparison.before.status }}</span>
        </div>
        <div class="automatic-settings">
          <button type="button" class="review-button secondary-review" :disabled="autoBusy || history.automation?.enabled" @click="readParts">读取打印件</button>
          <label>识别与调控目标
            <select v-model="history.autoPartId" :disabled="autoBusy || history.automation?.enabled">
              <option value="">选择零件</option>
              <option v-for="part in history.autoParts" :key="part.part_id" :value="part.part_id">第一块（{{ part.name || 'part_id=0' }}）</option>
            </select>
          </label>
          <label>正常激光功率 <strong>120 W</strong></label>
          <button type="button" class="review-button" :disabled="autoBusy || (!history.automation?.enabled && !canArm)" @click="toggleAutomatic">{{ history.automation?.enabled ? '关闭自动调控' : '启用自动调控' }}</button>
        </div>
        <p>正常功率 120 W。</p>
        <p v-if="history.automationError" class="automation-error">{{ history.automationError }}</p>
        <p v-if="history.automation?.message">{{ history.automation.message }}</p>
        <template v-if="operatorSteps.length">
          <p>{{ displayedComparison?.controlMode === 'automatic' ? '系统自动执行已接通的参数调控，设备操作按提示现场辅助。' : '手动调控方案，可在上位机执行相应操作。' }}</p>
          <ol class="operator-steps">
            <li v-for="step in operatorSteps" :key="step">{{ step }}</li>
          </ol>
          <p v-if="displayedComparison?.autoDetail">{{ displayedComparison.autoDetail }}</p>
          <div class="operator-footer">
            <span v-if="displayedComparison?.after" class="badge normal">图像复检正常</span>
            <span v-else-if="comparison?.status?.includes('等待复检')" class="badge review">{{ comparison.status }}</span>
            <span v-else-if="comparison?.status?.includes('发送激光功率')" class="badge review">{{ comparison.status }}</span>
            <button v-else-if="comparison?.active && (comparison.controlMode !== 'automatic' || comparison.autoAccepted || comparison.status === '自动调控待核对')" type="button" class="review-button" :disabled="!history.liveRunning" @click="history.confirmLiveAdjustment()">确认设备操作完成 · 开始复检</button>
          </div>
        </template>
        <p v-else>等待模型识别。正常打印时持续采集，无需操作。</p>
      </section>
      <div class="comparison-grid">
        <article v-for="item in comparisonImages" :key="item.title" class="evidence-card">
          <div class="evidence-heading"><strong>{{ item.title }}</strong><span v-if="item.row">第 {{ item.row.layer }} 层 · 熔化后</span></div>
          <img v-if="item.row?.image" :src="item.row.image" :alt="`${item.title}，第 ${item.row.layer} 层`" />
          <div v-else class="image-placeholder">{{ item.placeholder }}</div>
          <div class="evidence-caption" v-if="item.row"><span :class="['badge', item.row.kind]">{{ item.row.status }}</span><small v-if="Number.isFinite(item.row.confidence)">置信度 {{ percentage(item.row.confidence) }}</small><time>{{ item.row.time }}</time><small v-if="item.row.imageFile" class="capture-file" :title="item.row.imageFile">源图像 {{ item.row.imageFile }}</small></div>
          <div v-else class="evidence-caption muted">CH1 · 打印后图像</div>
        </article>
      </div>
      <p class="record-note" v-if="history.validationActive">回放中的调控步骤为软件流程验证。源图像来自真实打印实验，调控后图像取自历史正常功率层。所有回放指令仅在本软件内执行。</p>
      <p class="record-note" v-else-if="history.replayAvailable">回放验证依据历史图像的模型复检结果，未向设备发送调控指令。铺粉缺陷识别待接入。</p>
      <p class="record-note" v-if="history.liveAvailable">现场操作完成并确认后，使用后续实际采集的图像复检。</p>
      <div class="log-heading"><h3>逐层调控日志</h3><span>已记录 {{ history.rows.length }} 层</span></div>
      <div class="log-scroll">
        <table>
          <thead><tr><th>层号</th><th>{{ history.validationActive ? '回放时间' : '采集时间' }}</th><th>识别状态</th><th>调控状态</th><th>说明</th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.layer" :class="{ selected: history.selectedLayer === row.layer }">
              <td><button v-if="row.kind === 'defect'" class="layer-link" @click="history.select(row.layer)">第 {{ row.layer }} 层</button><span v-else>第 {{ row.layer }} 层</span></td>
              <td>{{ row.time }}</td>
              <td><span :class="['badge', row.kind]">{{ row.status }}</span><small v-if="Number.isFinite(row.confidence)" class="confidence">{{ percentage(row.confidence) }}</small></td>
              <td>{{ row.controlStatus || '—' }}</td><td class="muted">{{ row.detail || '—' }}<small v-if="Number.isFinite(row.inferenceMs)"> · {{ row.inferenceMs.toFixed(0) }} ms</small><small v-if="Number.isFinite(row.sourcePowerW)"> · 历史功率 {{ row.sourcePowerW }} W</small></td>
            </tr>
            <tr v-if="!rows.length"><td colspan="5" class="empty-log">等待采集与识别结果</td></tr>
          </tbody>
        </table>
      </div>
      <template v-if="history.commands.length">
        <div class="log-heading"><h3>实机调控指令记录</h3><span>{{ history.commands.length }} 条</span></div>
        <div class="log-scroll command-scroll">
          <table><thead><tr><th>发送时间</th><th>打印零件</th><th>状态</th><th>参数及回执</th></tr></thead>
            <tbody><tr v-for="command in history.commands" :key="command.id"><td>{{ formatTime(command.time) }}</td><td>{{ command.partName }}（{{ command.partId }}）</td><td>{{ command.status }}</td><td>{{ command.parameterText }}<br>{{ command.detail }}</td></tr></tbody>
          </table>
        </div>
        <p class="record-note">参数受理后，需确认设备实际执行并采集复检图像。</p>
      </template>
    </div>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ElMessageBox } from 'element-plus'

const props = defineProps({ history: { type: Object, required: true } })
const comparison = computed(() => props.history.comparison)
const autoBusy = ref(false)
const canArm = computed(() => props.history.autoPartId === 0 && props.history.autoParts.some(part => part.part_id === 0) && props.history.normalPower === 120)
async function readParts() {
  autoBusy.value = true
  try { await props.history.readAutomaticParts() }
  finally { autoBusy.value = false }
}
async function toggleAutomatic() {
  const enable = !props.history.automation?.enabled
  if (enable) {
    try {
      await ElMessageBox.confirm('请确认矫正图左上第一块对应上位机 part_id=0，第5～8块保持120 W。识别到第一块功率异常后，系统将自动把该块功率恢复至120 W。', '确认启用真实自动调控', { type: 'warning', confirmButtonText: '启用', cancelButtonText: '取消' })
    } catch { return }
  }
  autoBusy.value = true
  try { await props.history.configureAutomatic(enable) }
  finally { autoBusy.value = false }
}
const rows = computed(() => [...props.history.rows].sort((a, b) => b.layer - a.layer))
const current = computed(() => props.history.rows.find(row => row.layer === props.history.currentLayer))
const candidate = computed(() => rows.value.find(row => row.kind === 'defect' && row.layer === props.history.selectedLayer) || rows.value.find(row => row.kind === 'defect'))
const displayedComparison = computed(() => {
  if (comparison.value?.active || props.history.selectedLayer === null || comparison.value?.before?.layer === props.history.selectedLayer) return comparison.value
  return props.history.reviews.find(review => review.before.layer === props.history.selectedLayer) || null
})
const operatorSteps = computed(() => {
  const label = displayedComparison.value?.before?.label
  if (displayedComparison.value?.controlMode === 'validation') {
    if (label === 'HEW') return ['发现功率过高', '生成恢复120 W的参数指令（回放）', '等待下一层生效', '复检熔化后图像']
    if (label === 'LEL') return ['发现功率过低', '生成恢复120 W的参数指令（回放）', '暂停、重熔当前层并继续打印（回放流程）', '复检熔化后图像']
  }
  const automatic = displayedComparison.value?.controlMode === 'automatic'
  const power = props.history.normalPower
  const target = Number.isFinite(power) && power > 0 ? `${power} W` : '预先设定的正常功率'
  if (automatic && label === 'HEW') return [`自动恢复激光功率至${target}`, '等待参数生效', '自动检测后续层']
  if (automatic && label === 'LEL') return [`自动恢复激光功率至${target}`, '暂停 / 扫描当前层（现场辅助）', '继续打印（现场辅助）', '自动检测后续层']
  if (label === 'HEW') return ['暂停打印', `降低激光功率至${target}`, '继续打印']
  if (label === 'LEL') return ['暂停打印', `恢复激光功率至${target}`, '扫描当前层（重熔）', '继续打印']
  if (label === 'uneven') return ['暂停打印', '恢复正常铺粉量', '单铺粉（重铺粉）', '继续打印']
  return []
})
const comparisonImages = computed(() => [
  { title: '调控前图像', row: displayedComparison.value?.before || candidate.value, placeholder: '等待发现缺陷' },
  { title: '调控后图像', row: displayedComparison.value?.after, placeholder: '等待调控后复检图像' }
])
const percentage = confidence => `${(confidence * 100).toFixed(1)}%`
const formatTime = time => new Date(time).toLocaleString('zh-CN', { hour12: false })
</script>

<style scoped>
.record-panel { margin-bottom: 16px; border: 1px solid var(--am-card-border); border-radius: 4px; background: var(--am-card-bg); overflow: hidden; min-width: 0; }
.record-header { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; padding: 14px 18px; background: var(--am-card-bg-2); border-bottom: 1px solid var(--am-card-border); }
h2, h3 { margin: 0; color: var(--am-text); font-size: 16px; }
h3 { font-size: 14px; }
.source, .muted, .log-heading > span { color: var(--am-text-2); font-size: 12px; }
.record-header .badge { margin-left: auto; }
.record-content { padding: 16px 18px; }
.operator-plan { margin-bottom: 16px; padding: 12px; border: 1px solid var(--am-card-border); border-left: 3px solid var(--am-accent); border-radius: 4px; background: var(--am-card-bg-2); }
.operator-heading, .operator-footer { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.automatic-settings { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.automatic-settings label { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--am-text-2); }
.automatic-settings input,.automatic-settings select { width: 108px; min-width: 0; border: 1px solid var(--am-card-border); border-radius: 3px; padding: 6px 8px; background: var(--am-card-bg); color: var(--am-text); font: inherit; }
.secondary-review { background: var(--am-card-bg); color: var(--am-accent); }
.automation-error { color: var(--am-danger) !important; }
.operator-plan p { margin: 9px 0; font-size: 13px; color: var(--am-text-2); }
.operator-steps { display: flex; flex-wrap: wrap; gap: 6px 20px; padding-left: 24px; margin: 10px 0; }
.operator-steps li { padding: 7px 10px; border: 1px solid var(--am-card-border); background: var(--am-card-bg); border-radius: 3px; font-size: 14px; font-weight: 600; }
.operator-footer { justify-content: flex-end; }
.comparison-heading, .log-heading { display: flex; align-items: center; gap: 12px; justify-content: space-between; flex-wrap: wrap; margin-bottom: 12px; }
.comparison-heading > div { flex: 1; min-width: 220px; }
.comparison-heading p, .record-note { color: var(--am-text-2); font-size: 12px; line-height: 1.6; margin: 6px 0 0; }
.review-button { padding: 8px 12px; border: 1px solid var(--am-accent); border-radius: 3px; background: var(--am-accent); color: white; font: inherit; font-size: 13px; cursor: pointer; }
.review-button:disabled { opacity: .5; cursor: not-allowed; }
.comparison-grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 14px; }
.evidence-card { background: var(--am-card-bg-2); border: 1px solid var(--am-card-border); border-radius: 3px; overflow: hidden; min-width: 0; }
.evidence-heading { display: flex; justify-content: space-between; gap: 10px; padding: 10px 12px; font-size: 13px; }
.evidence-heading span { color: var(--am-text-2); }
.evidence-card img, .image-placeholder { display: block; width: 100%; height: clamp(180px,24vw,300px); object-fit: contain; background: #17212c; }
.image-placeholder { display: grid; place-items: center; background: var(--am-card-bg); color: var(--am-text-2); border-block: 1px solid var(--am-card-border); box-sizing: border-box; font-size: 13px; }
.evidence-caption { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 9px 12px; min-height: 28px; font-size: 12px; }
.evidence-caption time { margin-left: auto; color: var(--am-text-2); }
.capture-file { flex-basis: 100%; color: var(--am-text-2); overflow-wrap: anywhere; }
.record-note { margin: 10px 0; }
.log-heading { margin-top: 18px; }
.log-scroll { max-height: 280px; overflow: auto; border: 1px solid var(--am-card-border); border-radius: 3px; }
.command-scroll { max-height: 220px; }
table { border-collapse: collapse; width: 100%; min-width: 680px; text-align: left; font-size: 13px; }
th, td { padding: 10px 12px; border-bottom: 1px solid var(--am-card-border); vertical-align: middle; }
th { position: sticky; top: 0; background: var(--am-card-bg-2); color: var(--am-text-2); font-size: 12px; z-index: 1; white-space: nowrap; }
tr:last-child td { border-bottom: 0; }
tr.selected td { background: var(--am-card-bg-2); }
.badge { display: inline-flex; align-items: center; padding: 3px 7px; border: 1px solid currentColor; border-radius: 3px; font-size: 12px; line-height: 1.4; white-space: nowrap; color: var(--am-text-2); }
.badge.normal { color: #258260; }
.badge.defect { color: var(--am-danger); }
.badge.review { color: #b77821; }
.confidence { display: block; margin-top: 4px; color: var(--am-text-2); font-size: 11px; }
.layer-link { padding: 0; border: 0; background: none; text-decoration: underline; color: var(--am-accent); cursor: pointer; font: inherit; }
.empty-log { padding: 26px; text-align: center; color: var(--am-text-2); }
@media(max-width: 620px) { .comparison-grid { grid-template-columns: minmax(0,1fr); } .record-content { padding: 12px; } }
</style>
