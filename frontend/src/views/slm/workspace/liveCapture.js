const DEVICE = 'huake-crpbfm130-real'
const slots = [
  ['before', 'before', 'CH1', '铺粉后图像'],
  ['after', 'after', 'CH1', '熔化后图像'],
  ['ch2_before', 'before', 'CH2', '铺粉后图像（CH2）'],
  ['ch2_after', 'after', 'CH2', '熔化后图像（CH2）'],
  ['ir_before', 'before', 'CH3', '铺粉后红外图像'],
  ['ir_after', 'after', 'CH3', '熔化后红外图像']
]

export function attachLiveCapture(session, deviceId) {
  let timer
  let epoch = 0
  let baseline = null
  let polling = false
  const base = `/api/slm/workspace/devices/${encodeURIComponent(deviceId)}/live-capture`
  session.canLiveCapture = deviceId === DEVICE
  session.captureSource = 'history'
  session.liveCapture = null
  session.liveBusy = false
  session.liveError = ''
  session.liveConfig = { rgb1: 4, rgb2: 0, thermal: 'Optris', ir_index: 4, optris_sdk_dir: '',
    optris_exe: '', port: 'COM7', baud: 9600, threshold: 0.5, first_layer: 1, first_at_start: true, after_lookback_ms: 300, cycle_quiet_s: 3 }
  session.storageOptions = { save_data: false, save_dir: '' }

  async function request(path, body) {
    const response = await fetch(base + path, body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    })
    const data = await response.json()
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '采集接口请求失败')
    return data
  }

  function apply(status) {
    session.liveCapture = status
    if (!baseline || session.captureSource !== 'live') return
    const old = baseline
    const task = { id: status.runId || 'live-waiting', name: status.folder?.split(/[\\/]/).at(-1) || '现场采集', layers: null }
    const captures = Object.values(status.captures || {}).sort((a, b) => b.time.localeCompare(a.time))
    const latest = captures[0]
    const layer = latest?.layer ?? null
    const time = latest?.time?.replace('T', ' ') ?? null
    const images = {}
    const channels = slots.map(([key, phase, ch, name]) => {
      const capture = status.captures?.[phase]
      images[key] = {
        url: capture?.corrected ? `${capture.base}/${ch}/corrected` : null,
        rawUrl: capture ? `${capture.base}/${ch}/raw` : null,
        time: capture?.time?.replace('T', ' ') || '', layer: capture?.layer ?? null,
        available: !!capture?.corrected, w: 800, h: 600, sourceKind: 'live-capture',
        triggerDeltaMs: capture?.channelDeltaMs?.[Number(ch.slice(2)) - 1]
      }
      return { name, spec: '图像', rate: status.connected ? '振动触发' : '未连接', imageKey: key }
    })
    const records = status.records || []
    const parameters = old.parameters.map(parameter => ({
      ...parameter, value: parameter.id === 'current_layer' ? layer : parameter.id === 'data_time' ? time : null
    }))
    const access = { ...old.access, task, layer, time, images, channels, env: {}, alarms: [], rawRecords: [],
      records, torque: { t: [], scraper: [], platform: [], events: [], recoatDur: null },
      progress: { layer, total: null }, acquisition: { running: status.running, mode: 'live', layer } }
    const powder = images.before
    const recognition = { ...old.recognition, task, layer, time, available: false, label: '待接入',
      image: { url: powder.url, w: 800, h: 600, box: null } }
    const trace = { ...old.trace, task, layer, time, available: false, recordDiagnosis: null,
      image: { url: powder.url, width: 800, height: 600, content: [0, 0, 1, 1] }, partContours: [], bandContours: [] }
    session.manifest = { ...session.manifest, task }
    session.snapshot = { ...old, source: 'live-capture', layer, time, phase: '现场采集', parameters,
      access, recognition, trace, slice: null, controlSignal: null }
    session.statusLabel = status.running ? '正在采集' : status.connected ? '设备已连接 · 采集暂停' : '现场采集待连接'
  }

  async function poll() {
    if (polling || session.liveBusy) return
    const current = epoch
    polling = true
    try {
      const status = await request('/status')
      if (current === epoch && session.captureSource === 'live') {
        apply(status)
      }
    } catch (error) {
      if (current === epoch) session.liveError = error.message
    } finally { polling = false }
  }

  async function action(path, data = {}) {
    if (session.liveBusy) return
    session.liveBusy = true
    epoch += 1
    session.liveError = ''
    try {
      const status = await request(path, data)
      apply(status)
      return status
    } catch (error) {
      session.liveError = error.message
    } finally { session.liveBusy = false }
  }

  session.connectCapture = () => action('/connect', { ...session.liveConfig, ...session.storageOptions })
  session.startCapture = () => action('/start', { ...session.storageOptions, after_lookback_ms: session.liveConfig.after_lookback_ms, cycle_quiet_s: session.liveConfig.cycle_quiet_s })
  session.stopCapture = () => action('/stop')
  session.disconnectCapture = () => action('/disconnect')
  session.confirmLiveAdjustment = () => action('/confirm-adjustment')
  session.configureAutomatic = options => action('/automation', options)
  session.readAutomaticParts = async () => {
    const response = await fetch('/api/slm/control/manual/parts?device_id=' + encodeURIComponent(deviceId))
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail || '打印件读取失败')
    return data.parts || []
  }
  session.importLiveCalibration = async file => {
    if (file.size > 100000) throw new Error('标定 JSON 文件过大')
    const doc = JSON.parse(await file.text())
    await session.applyLiveCalibration(doc)
  }
  session.applyLiveCalibration = async doc => apply(await request('/calibration', doc))
  session.freezeCalibrationFrames = () => request('/calibration/sample', {})
  session.captureDirectories = path => request('/directories?path=' + encodeURIComponent(path || ''))
  session.capturePreviewUrl = (channel, view, revision) => `${base}/preview/${channel}?view=${view}&t=${revision}`

  return {
    async check() {
      if (!session.canLiveCapture) return null
      try { return await request('/status') } catch { return null }
    },
    start(snapshot, status) {
      baseline = snapshot
      session.captureSource = 'live'
      session.source = 'live-capture'
      if (status?.settings) {
        Object.assign(session.liveConfig, status.settings)
        session.storageOptions = { save_data: status.settings.save_data, save_dir: status.settings.save_dir }
      }
      if (status) apply(status)
      clearInterval(timer)
      epoch += 1
      poll()
      timer = setInterval(poll, 800)
    },
    dispose() {
      epoch += 1
      clearInterval(timer)
      timer = undefined
      baseline = null
    }
  }
}
