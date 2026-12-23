const DEMO_DEVICE = 'huake-crpbfm130-real'
const slots = [
  ['before', 'before', 'CH1', '铺粉后图像'],
  ['after', 'after', 'CH1', '熔化后图像'],
  ['ch2_before', 'before', 'CH2', '铺粉后图像（CH2）'],
  ['ch2_after', 'after', 'CH2', '熔化后图像（CH2）'],
  ['ir_before', 'before', 'CH3', '铺粉后红外图像'],
  ['ir_after', 'after', 'CH3', '熔化后红外图像']
]

// A continuous clock for the spliced validation sequence. Original capture
// timestamps remain available in the backend provenance files.
export function validationReplayTimes(layers, dataset) {
  const parse = stamp => Date.parse(stamp.replace(' ', 'T') + 'Z')
  const format = ms => new Date(ms).toISOString().slice(0, -1).replace('T', ' ')
  const start = parse(layers[0].after) + (dataset === 'low-power' ? 3600000 : 0)
  return layers.map((row, index) => {
    const after = start + index * 19000
    const recoatDuration = parse(row.before) - parse(row.after)
    return { ...row, after: format(after), before: format(after + recoatDuration) }
  })
}

export function attachImageDemo(session, deviceId) {
  let timer
  let index = 0
  let datasetRequest
  let baseline = null
  const base = `/api/slm/workspace/devices/${encodeURIComponent(deviceId)}/image-demo`

  function applyLayer() {
    const demo = session.imageDemo
    const old = baseline || session.snapshot
    if (!demo || !old) return
    const entry = demo.layers[index]
    if (!entry) return
    const task = { id: demo.taskName, name: demo.taskName, layers: demo.layers.length }
    const datasetQuery = '&dataset=' + encodeURIComponent(demo.dataset || 'archive')
    const images = { ...old.access.images }
    const channels = old.access.channels.filter(channel => !channel.imageKey)
    for (const [key, phase, channel, name] of slots) {
      const url = `${base}/frames/${entry.layer}/${phase}/${channel}`
      const corrected = demo.calibration.available
        ? url + '?view=corrected&rev=' + encodeURIComponent(demo.calibration.revision) + datasetQuery : null
      images[key] = { url: corrected, rawUrl: url + '?view=raw' + datasetQuery, time: entry[phase].slice(11),
        layer: entry.layer, w: 800, h: 600, available: !!corrected, distortionCorrected: !!corrected,
        sourceKind: 'historical-image-demo' }
      channels.push({ name, spec: '图像', rate: '历史回放', imageKey: key })
    }
    const time = entry.after
    const records = demo.layers.slice(Math.max(0, index - 5), index + 1).reverse().map(row => ({
      layer: row.layer, start: row.before, images: 6, imageTotal: 6, complete: true, state: '图像完整'
    }))
    const access = { ...old.access, task, layer: entry.layer, time, images, channels, records,
      progress: { layer: entry.layer, total: demo.layers.length } }
    const image = images.before
    const recognition = { ...old.recognition, task, layer: entry.layer, time,
      image: { url: image.url, w: 800, h: 600, box: null } }
    const trace = { ...old.trace, task, layer: entry.layer, time,
      image: { url: image.url, width: 800, height: 600, content: [0, 0, 1, 1] },
      partContours: [], bandContours: [] }
    if (demo.validation) {
      Object.assign(recognition, { available: false, label: '待接入' })
      Object.assign(trace, { available: false, recordDiagnosis: null })
    }
    const parameters = (old.parameters || []).map(parameter => {
      if (parameter.id === 'current_layer') return { ...parameter, value: entry.layer }
      if (parameter.id === 'data_time') return { ...parameter, value: time }
      return parameter
    })
    session.snapshot = { ...old, layer: entry.layer, time, phase: '历史图像回放', parameters,
      access, recognition, trace, slice: demo.slice ? { ...demo.slice, layer: entry.layer } : demo.validation ? null : old.slice,
      controlSignal: demo.validation ? null : old.controlSignal }
    demo.currentLayer = entry.layer
    if (demo.validation) demo.diagnosedLayer = null
  }

  function stop() {
    clearInterval(timer)
    timer = undefined
    if (session.imageDemo) {
      session.imageDemo.playing = false
      session.statusLabel = '历史图像回放暂停'
    }
  }
  function start() {
    if (!session.imageDemo || timer) return
    session.imageDemo.playing = true
    session.statusLabel = '历史图像回放中'
    timer = setInterval(() => {
      if (session.imageDemo.validation) {
        if (session.imageDemo.diagnosedLayer !== session.imageDemo.currentLayer) return
        if (index === session.imageDemo.layers.length - 1) {
          stop()
          session.imageDemo.finished = true
          session.statusLabel = '验证回放已结束'
          return
        }
      }
      index = (index + 1) % session.imageDemo.layers.length
      applyLayer()
    }, session.imageDemo.intervalMs)
  }
  session.toggleImageReplay = () => {
    if (session.imageDemo?.playing) stop()
    else if (session.imageDemo?.validation && session.imageDemo.finished) session.restartImageValidation()
    else start()
  }
  session.restartImageValidation = () => {
    if (!session.imageDemo?.validation) return
    stop()
    index = 0
    session.imageDemo.finished = false
    session.imageDemo.runRevision = (session.imageDemo.runRevision || 0) + 1
    applyLayer()
    start()
  }
  session.seekImageLayer = layer => {
    const next = session.imageDemo?.layers.findIndex(row => row.layer === layer) ?? -1
    if (next < 0) return
    stop()
    index = next
    applyLayer()
  }
  session.importImageCalibration = async file => {
    if (!session.imageDemo) return
    if (file.size > 100000) throw new Error('标定 JSON 文件过大')
    let doc
    try { doc = JSON.parse(await file.text()) } catch { throw new Error('标定 JSON 格式不正确') }
    const response = await fetch(base + '/calibration?dataset=' + encodeURIComponent(session.imageDemo.dataset || 'archive'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(doc)
    })
    const data = await response.json()
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '标定文件读取失败')
    session.imageDemo.calibration = data
    if (session.imageDemo.validation && session.imageDemo.slice) {
      for (const key of ['annotatedImage', 'sourcePhoto']) {
        session.imageDemo.slice[key] = session.imageDemo.slice[key].replace(/([?&]rev=)[^&]+/, (_, prefix) => prefix + encodeURIComponent(data.revision))
      }
    }
    applyLayer()
  }

  async function loadDataset(dataset, signal, autoplay) {
    const response = await fetch(`${base}?dataset=${encodeURIComponent(dataset)}`, { signal })
    if (!response.ok) throw new Error(`历史图像读取失败（${response.status}）`)
    const manifest = await response.json()
    if (signal.aborted) return false
    if (manifest.deviceId !== deviceId || !manifest.layers?.length) throw new Error('历史图像目录无有效层')
    if (manifest.validation) manifest.layers = validationReplayTimes(manifest.layers, manifest.dataset)
    session.imageDemo = { ...manifest, currentLayer: manifest.layers[0].layer, playing: false, finished: false,
      runRevision: 0, diagnosedLayer: null }
    session.manifest = { ...session.manifest, task: { id: manifest.taskName, name: manifest.taskName, layers: manifest.layers.length } }
    index = 0
    applyLayer()
    if (autoplay) start()
    else session.statusLabel = '等待开始验证回放'
    return true
  }
  session.selectImageDataset = async dataset => {
    if (session.captureSource !== 'history' || session.imageDemo?.dataset === dataset) return
    stop()
    datasetRequest?.abort()
    const request = new AbortController()
    datasetRequest = request
    session.imageDemoLoading = true
    session.imageDemoError = ''
    try { await loadDataset(dataset, request.signal, dataset === 'archive') }
    catch (error) { if (!request.signal.aborted) session.imageDemoError = error.message }
    finally { if (datasetRequest === request) session.imageDemoLoading = false }
  }

  return {
    dispose() { stop(); datasetRequest?.abort(); session.imageDemoLoading = false; session.imageDemo = null; index = 0; baseline = null },
    async open(signal) {
      if (deviceId !== DEMO_DEVICE) return false
      baseline = session.snapshot
      return loadDataset('high-power', signal, false)
    }
  }
}
