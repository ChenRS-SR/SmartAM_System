import { reactive, watch, onUnmounted } from 'vue'

const labels = {
  normal: ['正常', 'normal'],
  HEW: ['发现缺陷 · 功率过高', 'defect'],
  LEL: ['发现缺陷 · 功率过低', 'defect'],
  review: ['待复核', 'review'],
  uneven: ['发现缺陷 · 铺粉不均', 'defect']
}

function readHistory(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback } catch { return fallback }
}
function writeHistory(key, data) {
  try { localStorage.setItem(key, JSON.stringify(data)) } catch { /* Storage can be unavailable. */ }
}

export function useControlHistory(session, deviceId) {
  const history = reactive({
    rows: [], commands: [], comparison: null, reviews: [], selectedLayer: null,
    currentLayer: null, replayAvailable: false, liveAvailable: false, liveRunning: false, normalPower: 120,
    autoPartId: '', autoParts: [], automation: { enabled: false }, automationError: '',
    validationActive: false, validationDataset: '', validationOptions: [], validationPlaying: false,
    validationFinished: false, validationLoading: false, validationError: ''
  })
  const commandKey = `smartam-control-commands:v1:${deviceId}`
  const storedCommands = readHistory(commandKey, [])
  history.commands = Array.isArray(storedCommands) ? storedCommands : []
  let historyKey = ''
  let lastLayer = null
  let disposed = false
  const requests = new Map()

  function persist() {
    if (!historyKey || history.liveAvailable || history.validationActive) return
    writeHistory(historyKey, { rows: history.rows, comparison: history.comparison, reviews: history.reviews })
  }

  function resetContext(key, fresh = false) {
    if (key === historyKey) return
    for (const controller of requests.values()) controller.abort()
    requests.clear()
    historyKey = key
    const saved = fresh ? {} : readHistory(key, {})
    history.rows = Array.isArray(saved.rows) ? saved.rows.filter(row => row.status !== '识别中') : []
    history.comparison = saved.comparison || null
    history.reviews = Array.isArray(saved.reviews) ? saved.reviews : []
    if (history.comparison?.active) {
      history.comparison.active = false
      history.comparison.status = '回放复检暂停'
    }
    history.selectedLayer = null
    lastLayer = null
  }

  function updateVerification(row) {
    if (history.validationActive) {
      if (row.layer !== history.currentLayer) return
      const comparison = history.comparison
      if (row.kind === 'defect' && row.image && (!comparison || !comparison.active) &&
          row.layer > (comparison?.after?.layer ?? 0)) {
        if (comparison?.after) history.reviews.push(comparison)
        history.comparison = {
          active: true, before: { ...row }, after: null, controlMode: 'validation',
          status: '发现缺陷 · 自动生成调控方案', targetPower: 120, partId: 0
        }
        row.controlStatus = history.comparison.status
      } else if (comparison?.active && row.layer > comparison.before.layer) {
        if (row.label === 'normal' && row.image) {
          row.controlStatus = '调控成功（历史图像复检）'
          Object.assign(comparison, { active: false, after: { ...row }, status: row.controlStatus })
        } else {
          const elapsed = row.layer - comparison.before.layer
          comparison.status = elapsed === 1
            ? comparison.before.label === 'LEL' ? '调控中（回放）· 恢复120 W并重熔' : '调控中（回放）· 恢复120 W'
            : '调控中（回放）· 等待后续层复检'
          row.controlStatus = comparison.status
        }
      }
      return
    }
    const comparison = history.comparison
    if (!comparison?.active || row.source !== 'historical-image-demo' ||
        row.layer <= comparison.before.layer || row.layer > history.currentLayer) return
    row.controlStatus = '调控中（回放）'
    if (row.label === 'normal' && row.image) {
      comparison.active = false
      comparison.status = '调控成功（回放验证）'
      comparison.after = { ...row }
      row.controlStatus = comparison.status
    }
  }

  async function observe() {
    const frame = session.snapshot
    const demo = session.imageDemo
    if (session.captureSource === 'live') {
      const status = session.liveCapture
      if (!status) return
      const key = `live:${deviceId}:${status.runId || 'waiting'}`
      resetContext(key)
      history.liveAvailable = true
      history.liveRunning = status.running
      history.replayAvailable = false
      history.validationActive = false
      history.validationOptions = []
      history.currentLayer = frame?.layer ?? null
      history.rows = status.rows || []
      history.comparison = status.comparison || null
      history.reviews = status.reviews || []
      history.automation = status.automation || { enabled: false }
      if (history.automation.enabled) {
        history.autoPartId = history.automation.part_id
        history.normalPower = history.automation.normal_power
      }
      return
    }
    history.liveAvailable = false
    history.liveRunning = false
    history.validationActive = !!demo?.validation
    history.validationDataset = demo?.dataset || ''
    history.validationOptions = demo?.datasets || []
    history.validationPlaying = !!demo?.playing
    history.validationFinished = !!demo?.finished
    history.validationLoading = !!session.imageDemoLoading
    history.validationError = session.imageDemoError || ''
    if (!frame || !Number.isInteger(frame.layer)) return
    const taskId = frame.access?.task?.id || 'archive'
    const revision = demo?.calibration?.revision || 'unregistered'
    const historyVersion = demo ? 'v3' : 'v1'
    const replayRun = history.validationActive ? `:${demo?.runRevision || 0}` : ''
    resetContext(`smartam-control-history:${historyVersion}:${deviceId}:${taskId}:${revision}${replayRun}`, history.validationActive)
    history.currentLayer = frame.layer
    history.replayAvailable = !!demo?.calibration?.available
    if (history.comparison?.active && lastLayer !== null && frame.layer < lastLayer) {
      history.comparison.active = false
      history.comparison.status = '回放跳转，复检暂停'
    }
    lastLayer = frame.layer
    const existing = history.rows.find(row => row.layer === frame.layer)
    if (existing?.label || requests.has(frame.layer)) {
      if (existing?.label) {
        updateVerification(existing)
        if (demo?.validation) demo.diagnosedLayer = frame.layer
      }
      persist()
      return
    }

    const row = existing || {
      layer: frame.layer, time: frame.time || '—',
      image: demo ? null : frame.access?.images?.after?.url || null,
      source: demo ? 'historical-image-demo' : 'device-record',
      label: null, confidence: null, kind: 'pending', controlStatus: '', detail: ''
    }
    row.status = demo?.calibration?.available ? '识别中' : demo ? '待标定' : '待识别'
    if (!existing) history.rows.push(row)
    // Vue wraps the array items in proxies; mutate its stored entry so the UI updates.
    const entry = history.rows.find(item => item.layer === frame.layer)

    if (!demo?.calibration?.available) {
      const recognition = frame.recognition
      if (!demo && recognition && recognition.available !== false && recognition.layer === frame.layer) {
        const name = String(recognition.label || '')
        if (name === '正常' || name === 'normal') {
          entry.label = 'normal'; entry.status = '正常'; entry.kind = 'normal'
        } else if (name === '异常' || name === 'defect') {
          entry.label = 'defect'; entry.status = '发现缺陷'; entry.kind = 'defect'
        }
      }
      persist()
      return
    }

    const key = historyKey
    const controller = new AbortController()
    requests.set(frame.layer, controller)
    const datasetQuery = '&dataset=' + encodeURIComponent(demo.dataset || 'archive')
    const url = `/api/slm/workspace/devices/${encodeURIComponent(deviceId)}/image-demo/diagnosis/${frame.layer}?rev=${encodeURIComponent(revision)}${datasetQuery}`
    try {
      const response = await fetch(url, { signal: controller.signal })
      const result = await response.json()
      if (!response.ok) throw new Error(result.detail || '识别请求失败')
      if (disposed || key !== historyKey || controller.signal.aborted || result.layer !== entry.layer) return
      if (!Object.hasOwn(result, 'imagePhase')) throw new Error('熔化阶段核验接口尚未更新')
      entry.label = result.label
      entry.confidence = result.confidence
      entry.time = demo.validation ? frame.time : result.time
      // The diagnostic endpoint screens both captures. Display the exact
      // corrected CH1 image used for inference, including a corrected phase swap.
      const phase = result.imagePhase
      entry.image = ['before', 'after'].includes(phase)
        ? `/api/slm/workspace/devices/${encodeURIComponent(deviceId)}/image-demo/frames/${entry.layer}/${phase}/CH1?view=${result.imageView || 'corrected'}&rev=${encodeURIComponent(revision)}${datasetQuery}`
        : null
      entry.imageFile = result.imageFile || null
      entry.partId = result.partId
      entry.inferenceMs = result.elapsed_ms
      entry.sourcePowerW = result.sourcePowerW
      entry.sourceLayer = result.sourceLayer
      const [status, kind] = labels[result.label] || labels.review
      entry.status = phase ? status : '图像待复核'
      entry.kind = kind
      entry.detail = result.detail || (result.label === 'HEW' ? '建议暂停后恢复正常功率'
        : result.label === 'LEL' ? '建议暂停后恢复正常功率并按现场条件重熔'
        : result.label === 'review' ? '模型置信度不足，待复核'
        : demo.validation ? '正常打印' : '打印后三通道功率识别')
      updateVerification(entry)
      if (demo.validation && history.currentLayer === entry.layer) demo.diagnosedLayer = entry.layer
    } catch (error) {
      if (!disposed && key === historyKey && !controller.signal.aborted) {
        entry.status = '识别待接入'
        entry.kind = 'pending'
        entry.detail = String(error.message)
        if (demo.validation && history.currentLayer === entry.layer && demo.playing) session.toggleImageReplay()
      }
    } finally {
      if (requests.get(frame.layer) === controller) requests.delete(frame.layer)
      if (!disposed && key === historyKey) persist()
    }
  }

  history.select = layer => { history.selectedLayer = layer }
  history.selectValidationDataset = dataset => session.selectImageDataset?.(dataset)
  history.restartValidation = () => session.restartImageValidation?.()
  history.toggleValidation = () => session.toggleImageReplay?.()
  history.confirmLiveAdjustment = () => session.confirmLiveAdjustment?.()
  history.readAutomaticParts = async () => {
    history.automationError = ''
    try {
      history.autoParts = (await session.readAutomaticParts()).filter(part => part.part_id === 0)
      if (!history.autoParts.some(part => part.part_id === history.autoPartId)) history.autoPartId = history.autoParts[0]?.part_id ?? ''
      if (!history.autoParts.length) history.automationError = '上位机当前未返回第一块（part_id=0）'
    } catch (error) { history.automationError = error.message }
  }
  history.configureAutomatic = async enabled => {
    history.automationError = ''
    const status = await session.configureAutomatic({ enabled, part_id: history.autoPartId === '' ? null : history.autoPartId,
      normal_power: Number.isFinite(history.normalPower) ? history.normalPower : null })
    if (!status) history.automationError = session.liveError || '自动调控配置失败'
  }
  history.startReview = row => {
    if (!history.replayAvailable || row?.kind !== 'defect' || !row.image || history.comparison?.active) return
    if (history.comparison?.after) {
      history.reviews = history.reviews.filter(review => review.before.layer !== history.comparison.before.layer)
      history.reviews.push(history.comparison)
    }
    history.comparison = { active: true, status: '调控中（回放验证）', before: { ...row }, after: null }
    row.controlStatus = '调控中（回放）'
    history.selectedLayer = row.layer
    lastLayer = row.layer
    session.seekImageLayer(row.layer)
    if (!session.imageDemo.playing) session.toggleImageReplay()
    persist()
  }

  history.recordCommand = event => {
    if (!event?.id) return
    const existing = history.commands.find(command => command.id === event.id)
    if (existing) Object.assign(existing, event)
    else history.commands.unshift({ ...event })
    history.commands = history.commands.slice(0, 200)
    writeHistory(commandKey, history.commands)
  }

  watch([
    () => session.snapshot?.layer,
    () => session.snapshot?.access?.task?.id,
    () => session.imageDemo?.calibration?.revision,
    () => session.imageDemo?.dataset,
    () => session.imageDemo?.runRevision,
    () => session.imageDemo?.playing,
    () => session.imageDemo?.finished,
    () => session.imageDemoLoading,
    () => session.imageDemoError,
    () => session.snapshot?.recognition?.label,
    () => session.captureSource,
    () => session.liveCapture
  ], observe, { immediate: true })
  onUnmounted(() => {
    disposed = true
    for (const controller of requests.values()) controller.abort()
    requests.clear()
  })
  return history
}
