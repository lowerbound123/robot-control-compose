import { object } from './agent-capabilities'
import type { Payload } from './commands'
import type { LiveTool } from './live-tools'

export type LivePhase = 'connecting' | 'connected' | 'closing' | 'ended'
type Update = (phase: LivePhase, message: string) => void
type PendingResponse = { id: string; calls: Payload[] }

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
  constructor(private audio: HTMLAudioElement, private run: LiveTool, private update: Update,
    private onMicrophone: (stream: MediaStream) => void) {}

  async start() {
    this.update('connecting', '正在连接语音…')
    this.timer = setTimeout(() => this.finish('语音连接超时。'), 45000)
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof RTCPeerConnection === 'undefined')
        throw Error('请通过 localhost 或 HTTPS，在支持麦克风和 WebRTC 的浏览器中打开。')
      const mic = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (this.abort.signal.aborted) { mic.getTracks().forEach(track => track.stop()); return }
      this.mic = mic
      this.onMicrophone(mic)
      const peer = this.peer = new RTCPeerConnection()
      for (const track of mic.getAudioTracks()) peer.addTrack(track, mic)
      peer.ontrack = ({ track }) => {
        if (this.abort.signal.aborted) return
        this.audio.srcObject = new MediaStream([track])
        void this.audio.play().catch(() => { if (!this.abort.signal.aborted) this.audio.controls = true })
      }
      peer.onconnectionstatechange = () => {
        if (peer.connectionState === 'failed' || peer.connectionState === 'closed') this.finish('语音连接已断开。')
      }
      const events = this.events = peer.createDataChannel('oai-events')
      events.onmessage = ({ data }) => {
        try { void this.onEvent(JSON.parse(data)).catch(() => this.finish('语音事件处理失败。')) }
        catch { this.finish('语音事件格式错误。') }
      }
      events.onclose = () => this.finish('语音通道已断开。')
      events.onerror = () => this.finish('语音通道出错。')
      const offer = await peer.createOffer()
      await peer.setLocalDescription(offer)
      const response = await fetch('/ai/live/session', { method: 'POST', mode: 'same-origin', redirect: 'error',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sdp: offer.sdp }), signal: this.abort.signal })
      if (!response.ok) throw Error(`无法建立 GPT-Live 会话（HTTP ${response.status}）。`)
      const answer = await response.json()
      if (answer?.transport?.type !== 'webrtc' || typeof answer.transport.sdp !== 'string' || !answer.session?.id)
        throw Error('GPT-Live 握手响应无效。')
      this.abort.signal.throwIfAborted()
      await peer.setRemoteDescription({ type: 'answer', sdp: answer.transport.sdp })
    } catch (error) { this.finish(error instanceof Error ? error.message : '语音连接失败。') }
  }

  private send(event: Payload) { this.events!.send(JSON.stringify(event)) }

  private async onEvent(message: Payload) {
    if (message.type === 'session.closed') { this.finish('语音通话已结束。'); return }
    if (this.abort.signal.aborted) return
    if (message.type === 'error') { this.finish('GPT-Live 返回错误，请检查会话模型权限与配置。'); return }
    if (message.type === 'session.started' && this.phase === 'connecting') {
      clearTimeout(this.timer)
      this.phase = 'connected'
      this.update(this.phase, '语音通话中')
      return
    }
    const event = message.event, delegation = message.delegation_id
    if (this.phase !== 'connected' || message.type !== 'response.event' || !object(event) || typeof delegation !== 'string') return
    const response = object(event.response) ? event.response : undefined
    if (event.type === 'response.created' && typeof response?.id === 'string') {
      this.pending.set(delegation, { id: response.id, calls: [] })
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
      this.pending.delete(delegation)
      this.update(this.phase, '语音委托未完成。')
      return
    }
    if (event.type !== 'response.completed') return
    this.pending.delete(delegation)
    for (const call of turn.calls) {
      let output: Payload
      try {
        if (turn.calls.length !== 1 || typeof call.name !== 'string' || typeof call.arguments !== 'string')
          throw Error('语音委托必须逐条执行。')
        output = await this.run(call.name, JSON.parse(call.arguments), this.abort.signal)
      } catch (error) { output = { error: error instanceof Error ? error.message : '语音工具失败。' } }
      if (this.abort.signal.aborted) return
      this.send({ type: 'response.item.create', item: { type: 'function_call_output', call_id: call.call_id, output: JSON.stringify(output) } })
    }
    if (turn.calls.length) this.send({ type: 'response.create' })
  }

  close() {
    if (this.phase === 'ended' || this.phase === 'closing') return
    if (this.phase !== 'connected' || this.events?.readyState !== 'open') { this.finish('已取消语音连接。'); return }
    this.phase = 'closing'
    this.update(this.phase, '正在结束通话…')
    this.abort.abort()
    this.mic?.getAudioTracks().forEach(track => { track.enabled = false })
    this.timer = setTimeout(() => this.finish('通话已断开，未收到服务端结束回执。'), 15000)
    try { this.send({ type: 'session.close' }) } catch { this.finish('语音通道已断开。') }
  }

  dispose() { this.finish('语音通话已结束。') }

  private finish(message: string) {
    if (this.phase === 'ended') return
    this.phase = 'ended'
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
