import { attachImageDemo } from './imageDemo'
import { attachLiveCapture } from './liveCapture'
import { reactive } from 'vue'
import { standardDevice } from '../../../utils/deviceNames'

// 档案与缺失参数演示分离；离开、重试时释放本设备计时器与请求。
export function createRecordSession(deviceId) {
  const session = reactive({ caseId: deviceId, manifest: null, snapshot: null, device: null,
    playing: false, loading: false, error: '', statusLabel: '档案已载入', source: 'device-record', imageDemo: null, imageDemoError: '' })
  const imageDemo = attachImageDemo(session, deviceId)
  const live = attachLiveCapture(session, deviceId)
  let archiveSnapshot = null
  let archiveManifest = null
  let demoTimer
  let pollController
  let controller
  let disposed = false
  session.open = async () => {
    clearInterval(demoTimer)
    imageDemo.dispose()
    live.dispose()
    session.imageDemoError = ''
    controller?.abort()
    pollController?.abort()
    const request = new AbortController()
    controller = request
    session.loading = true
    session.error = ''
    let timedOut = false
    const timeout = setTimeout(() => { timedOut = true; request.abort() }, 15000)
    // 重试时撤下旧快照，避免请求失败后仍允许对旧区域提交方案。
    session.snapshot = null
    try {
      const response = await fetch(`/api/slm/workspace/devices/${encodeURIComponent(deviceId)}`, { signal: request.signal })
      if (!response.ok) throw new Error(`设备数据读取失败（${response.status}）`)
      const result = await response.json()
      if (result.schemaVersion !== 1 || result.manifest?.deviceId !== deviceId || result.snapshot?.caseId !== deviceId) {
        throw new Error('设备数据与当前工作区不匹配')
      }
      if (disposed || request.signal.aborted) return
      session.device = standardDevice(result.device)
      for (const name of ['access', 'recognition', 'trace']) result.snapshot[name].device.name = session.device.name
      session.manifest = result.manifest
      session.snapshot = result.snapshot
      archiveSnapshot = result.snapshot
      archiveManifest = result.manifest
      const liveStatus = await live.check()
      if (disposed || request.signal.aborted) return
      if (session.canLiveCapture && liveStatus && (liveStatus.connected || session.captureSource === 'live')) {
        live.start(archiveSnapshot, liveStatus)
        return
      }
      session.captureSource = 'history'
      session.source = 'device-record'
      try {
        if (await imageDemo.open(request.signal)) return
      } catch (error) {
        if (!request.signal.aborted) session.imageDemoError = error.message
      }
      if (disposed || request.signal.aborted) return
      if (session.canLiveCapture) {
        session.statusLabel = '档案已载入'
        return
      }
      session.playing = true
      session.statusLabel = '采集中'
      let refreshing = false
      // 同一设备单请求轮询；离开或切换时取消请求，防止旧响应覆盖新页面。
      demoTimer = setInterval(async () => {
        if (refreshing || disposed || request.signal.aborted) return
        refreshing = true
        const poll = new AbortController()
        pollController = poll
        const deadline = setTimeout(() => poll.abort(), 10000)
        try {
          const response = await fetch(`/api/slm/workspace/devices/${encodeURIComponent(deviceId)}`, {signal: poll.signal})
          if (!response.ok) throw new Error(`设备状态刷新失败（${response.status}）`)
          const next = await response.json()
          if (next.snapshot?.caseId !== deviceId) throw new Error('设备数据与当前工作区不匹配')
          if (disposed || request.signal.aborted || poll.signal.aborted || session.captureSource === 'live') return
          for (const name of ['access', 'recognition', 'trace']) next.snapshot[name].device.name = session.device.name
          session.snapshot = next.snapshot
          session.error = ''
        } catch (e) {
          if (!disposed && !request.signal.aborted && e.name !== 'AbortError') session.error = e.message
        } finally { clearTimeout(deadline); refreshing = false }
      }, 2000)
    } catch (e) {
      if (!disposed && controller === request) {
        if (timedOut) session.error = '设备数据读取超时，请重试'
        else if (!request.signal.aborted) session.error = e.message
      }
    } finally {
      clearTimeout(timeout)
      if (!disposed && controller === request) session.loading = false
    }
  }
  session.selectCaptureSource = async source => {
    if (!session.canLiveCapture || source === session.captureSource || !archiveSnapshot) return
    const status = await live.check()
    if (!status) { session.liveError = '现场采集接口不可用'; return }
    if (source === 'history' && status.connected) {
      session.liveError = '请先断开现场采集设备，再切换历史回放'
      return
    }
    clearInterval(demoTimer)
    pollController?.abort()
    imageDemo.dispose()
    live.dispose()
    session.snapshot = archiveSnapshot
    session.manifest = archiveManifest
    if (source === 'live') {
      session.source = 'live-capture'
      live.start(archiveSnapshot, status)
      return
    }
    session.captureSource = 'history'
    session.source = 'device-record'
    try { await imageDemo.open(new AbortController().signal) }
    catch (error) { session.imageDemoError = error.message }
  }
  session.dispose = () => { disposed = true; clearInterval(demoTimer); imageDemo.dispose(); live.dispose(); controller?.abort(); pollController?.abort() }
  return session
}
