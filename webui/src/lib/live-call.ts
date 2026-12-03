import { object } from './agent-capabilities'
import type { Payload } from './commands'
import type { LiveTool } from './live-tools'
import { audit, type AuditSink } from './session-log'
import { requestedCameras, liveImageMessage, type CameraFrame } from './camera-request'
import type { CameraId } from './camera/types'

export type LivePhase = 'connecting' | 'connected' | 'closing' | 'ended'
export type LiveUpdate = (phase: LivePhase, message: string) => void
type ReasoningOutcome = 'succeeded' | 'failed' | 'cancelled'
export type LiveSession = { run: LiveTool; audit: AuditSink; beginReasoning(): (state: ReasoningOutcome) => void; cameraFrames(cameras: CameraId[], signal: AbortSignal): Promise<CameraFrame[]> }
type PendingResponse = { id: string; calls: Payload[]; finish: (state: ReasoningOutcome) => void }

// Only completed Responses turns may submit tools. Partial speech and argument deltas have no side effects.
export class LiveCall {
  private readonly abort = new AbortController()
  private phase: LivePhase = 'connecting'
  private peer?: RTCPeerConnection
  private events?: RTCDataChannel
  private mic?: MediaStream
  private timer?: ReturnType<typeof setTimeout>
  private pending = new Map<string, PendingResponse>()
  private seen = new Set<string>()
  private inputText = ''
  private newUtterance = true
  private lastInputEnd = 0
  private lastInputAt = -Infinity
  private imageGrant?: { delegation: string; cameras: CameraId[] }
  constructor(private audio: HTMLAudioElement, private session: LiveSession, private update: LiveUpdate,
    private onMicrophone: (stream: MediaStream) => void, private voice = 'marin') {}

  private log(type: string, data?: Payload) { audit(this.session.audit, `live.${type}`, data) }

  async start() {
    this.log('call.requested')
    this.update('connecting', '正在连接语音…')
    this.timer = setTimeout(() => this.finish('语音连接超时。', 'connect_timeout'), 45000)
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof RTCPeerConnection === 'undefined')
        throw Error('请通过 localhost 或 HTTPS，在支持麦克风和 WebRTC 的浏览器中打开。')
      const mic = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (this.abort.signal.aborted) { mic.getTracks().forEach(track => track.stop()); return }
      this.mic = mic
      this.log('microphone.ready')
      this.onMicrophone(mic)
      const peer = this.peer = new RTCPeerConnection()
      for (const track of mic.getAudioTracks()) peer.addTrack(track, mic)
      peer.ontrack = ({ track }) => {
        if (this.abort.signal.aborted) return
        this.audio.srcObject = new MediaStream([track])
        void this.audio.play().then(() => {
          if (!this.abort.signal.aborted) this.log('playback.started')
        }).catch(() => {
          if (!this.abort.signal.aborted) { this.log('playback.blocked'); this.audio.controls = true }
        })
      }
      peer.onconnectionstatechange = () => {
        if (peer.connectionState === 'failed' || peer.connectionState === 'closed') this.finish('语音连接已断开。', 'peer_disconnected')
      }
      const events = this.events = peer.createDataChannel('oai-events')
      events.onmessage = ({ data }) => {
        try { void this.onEvent(JSON.parse(data)).catch(() => this.finish('语音事件处理失败。', 'event_error')) }
        catch { this.finish('语音事件格式错误。', 'invalid_event') }
      }
      events.onclose = () => this.finish('语音通道已断开。', 'channel_closed')
      events.onerror = () => this.finish('语音通道出错。', 'channel_error')
      const offer = await peer.createOffer()
      await peer.setLocalDescription(offer)
      const response = await fetch('/ai/live/session', { method: 'POST', mode: 'same-origin', redirect: 'error',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sdp: offer.sdp, voice: this.voice }), signal: this.abort.signal })
      this.log('handshake', { httpStatus: response.status })
      if (!response.ok) throw Error(`无法建立 GPT-Live 会话（HTTP ${response.status}）。`)
      const answer = await response.json()
      if (answer?.transport?.type !== 'webrtc' || typeof answer.transport.sdp !== 'string' || !answer.session?.id)
        throw Error('GPT-Live 握手响应无效。')
      this.abort.signal.throwIfAborted()
      await peer.setRemoteDescription({ type: 'answer', sdp: answer.transport.sdp })
    } catch (error) { this.finish(error instanceof Error ? error.message : '语音连接失败。', 'connect_error') }
  }

  private send(event: Payload) { this.events!.send(JSON.stringify(event)) }

  private async onEvent(message: Payload) {
    if (message.type === 'session.closed') { this.finish('语音通话已结束。', 'session_closed'); return }
    if (this.abort.signal.aborted) return
    if (message.type === 'error') { this.finish('GPT-Live 返回错误，请检查会话模型权限与配置。', 'provider_error'); return }
    if (message.type === 'session.started' && this.phase === 'connecting') {
      clearTimeout(this.timer)
      this.phase = 'connected'
      this.log('call.connected')
      this.update(this.phase, '语音通话中')
      return
    }
    if (this.phase !== 'connected') return
    // Log the presence of speech on each side without copying transcript fragments.
    if (message.type === 'session.input_transcript.delta' || message.type === 'session.output_transcript.delta') {
      if (typeof message.delta === 'string' && message.delta.length) {
        if (message.type === 'session.input_transcript.delta') {
          this.imageGrant = undefined
          const gap = typeof message.start_ms === 'number' ? message.start_ms - this.lastInputEnd : performance.now() - this.lastInputAt
          if ((this.newUtterance && gap > 600) || gap > 2000) this.inputText = ''
          this.newUtterance = false
          this.lastInputAt = performance.now()
          this.inputText += message.delta
          if (this.inputText.length > 4000) this.inputText = '[oversized]'
          if (typeof message.end_ms === 'number') this.lastInputEnd = message.end_ms
        } else this.newUtterance = true
        this.log(message.type === 'session.input_transcript.delta' ? 'input_transcript.delta' : 'output_transcript.delta')
      }
      return
    }
    if (message.type === 'session.delegation.created') {
      const id = object(message.delegation) ? message.delegation.id : message.delegation_id
      const cameras = performance.now() - this.lastInputAt < 30000 ? requestedCameras(this.inputText) : []
      this.imageGrant = typeof id === 'string' && cameras.length ? { delegation: id, cameras } : undefined
      this.inputText = ''
      this.newUtterance = true
      this.log('delegation.created')
      return
    }
    const event = message.event, delegation = message.delegation_id
    if (message.type !== 'response.event' || !object(event) || typeof delegation !== 'string') return
    const response = object(event.response) ? event.response : undefined
    if (event.type === 'response.created' && typeof response?.id === 'string') {
      const previous = this.pending.get(delegation)
      if (previous?.id === response.id) return
      previous?.finish('cancelled')
      this.log('delegation.response.started')
      this.pending.set(delegation, { id: response.id, calls: [], finish: this.session.beginReasoning() })
      return
    }
    const turn = this.pending.get(delegation)
    if (!turn) return
    if (event.type === 'response.output_item.done' && object(event.item) && event.item.type === 'function_call' &&
        (event.item.status === undefined || event.item.status === 'completed') && typeof event.item.call_id === 'string' && !this.seen.has(event.item.call_id)) {
      this.seen.add(event.item.call_id)
      turn.calls.push(event.item)
      return
    }
    if (response?.id !== turn.id) return
    if (['response.failed', 'response.incomplete', 'response.cancelled'].includes(String(event.type))) {
      this.log('delegation.response.ended', { status: String(event.type).slice('response.'.length) })
      turn.finish(event.type === 'response.cancelled' ? 'cancelled' : 'failed')
      this.pending.delete(delegation)
      this.update(this.phase, '语音委托未完成。')
      return
    }
    if (event.type !== 'response.completed') return
    this.log('delegation.response.ended', { status: 'completed' })
    turn.finish('succeeded')
    this.pending.delete(delegation)
    for (const call of turn.calls) {
      let output: Payload
      const tool = typeof call.name === 'string' && ['robot_status', 'change_task', 'mcp_catalog', 'mcp_call', 'camera_snapshot', 'background_status'].includes(call.name) ? call.name : 'unknown'
      let images: Payload[] = []
      try {
        if (turn.calls.length !== 1 || typeof call.name !== 'string' || typeof call.arguments !== 'string')
          throw Error('语音委托必须逐条执行。')
        const args = JSON.parse(call.arguments)
        this.log('tool.called', { tool })
        if (call.name === 'camera_snapshot') {
          const grant = this.imageGrant
          if (!grant || grant.delegation !== delegation || !object(args) || Object.keys(args).length)
            throw Error('本轮没有明确的看图请求。请用户说“看看头部相机画面”并指明需要的视角。')
          const frames = await this.session.cameraFrames(grant.cameras, this.abort.signal)
          const maxSize = this.peer?.sctp?.maxMessageSize || 65536
          const items = await Promise.all(frames.map(frame => liveImageMessage(frame, maxSize)))
          this.abort.signal.throwIfAborted()
          if (this.imageGrant !== grant) throw Error('语音输入已变化，未发送画面。')
          this.imageGrant = undefined
          images = items
          output = { cameras: grant.cameras, status: 'captured' }
        } else output = await this.session.run(call.name, args, this.abort.signal, delegation, content => {
          if (this.phase !== 'connected' || this.events?.readyState !== 'open') return
          // Responses delegation IDs are not client delegation IDs; use general session context.
          try { this.send({ type: 'session.commentary.append', delegation_id: null, content }) }
          catch { this.log('work.notification_failed') }
        })
        this.log('tool.finished', { tool, status: output.background ? 'accepted' : 'succeeded' })
      } catch (error) {
        this.log('tool.finished', { tool, status: this.abort.signal.aborted ? 'cancelled' : 'failed' })
        output = { error: error instanceof Error ? error.message : '语音工具失败。' }
      }
      if (this.abort.signal.aborted) return
      this.send({ type: 'response.item.create', item: { type: 'function_call_output', call_id: call.call_id, output: JSON.stringify(output) } })
      for (const item of images) this.send({ type: 'response.item.create', item })
    }
    if (turn.calls.length) this.send({ type: 'response.create' })
  }

  close() {
    if (this.phase === 'ended' || this.phase === 'closing') return
    if (this.phase !== 'connected' || this.events?.readyState !== 'open') { this.finish('已取消语音连接。', 'cancelled'); return }
    this.phase = 'closing'
    this.update(this.phase, '正在结束通话…')
    this.abort.abort()
    this.mic?.getAudioTracks().forEach(track => { track.enabled = false })
    this.timer = setTimeout(() => this.finish('通话已断开，未收到服务端结束回执。', 'close_timeout'), 15000)
    try { this.send({ type: 'session.close' }) } catch { this.finish('语音通道已断开。', 'channel_closed') }
  }

  dispose() { this.finish('语音通话已结束。', 'page_closed') }

  private finish(message: string, reason: string) {
    if (this.phase === 'ended') return
    this.phase = 'ended'
    for (const turn of this.pending.values()) turn.finish('cancelled')
    this.pending.clear()
    this.inputText = ''
    this.imageGrant = undefined
    this.log('call.ended', { reason })
    this.abort.abort()
    clearTimeout(this.timer)
    this.events?.close()
    this.peer?.close()
    this.mic?.getTracks().forEach(track => track.stop())
    this.audio.srcObject = null
    this.audio.controls = false
    this.update(this.phase, message)
  }
}
