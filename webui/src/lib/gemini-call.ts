import { object } from './agent-capabilities'
import { requestedCameras } from './camera-request'
import { geminiPost, neonDelegate } from './gemini-delegate'
import type { LiveSession, LiveUpdate } from './live-call'
import type { Payload } from './commands'
import { audit } from './session-log'

const socketEndpoint = 'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained'

export class GeminiCall {
  private readonly abort = new AbortController()
  private socket?: WebSocket
  private mic?: MediaStream
  private capture?: AudioWorkletNode
  private source?: MediaStreamAudioSourceNode
  private timer?: ReturnType<typeof setTimeout>
  private connected = false
  private audioEnd = 0
  private readonly playback = new Set<AudioBufferSourceNode>()
  private readonly pending = new Map<string, AbortController>()
  private readonly seen = new Set<string>()
  private transcript = ''
  private inputAt = -Infinity
  private utteranceEnded = false
  private inputRevision = 0

  constructor(private context: AudioContext, private voice: string, private session: LiveSession,
    private update: LiveUpdate, private onMicrophone: (stream: MediaStream) => void) {}

  private log(event: string, data?: Payload) { audit(this.session.audit, 'live.' + event, data) }

  async start() {
    this.log('call.requested', { provider: 'gemini', voice: this.voice })
    this.update('connecting', '正在连接 Gemini 语音…')
    this.timer = setTimeout(() => this.finish('语音连接超时。', 'connect_timeout'), 45000)
    const { signal } = this.abort
    try {
      if (!navigator.mediaDevices?.getUserMedia || !this.context.audioWorklet)
        throw Error('请通过 localhost 或 HTTPS，在支持 Web Audio 的浏览器中打开。')
      await this.context.resume()
      signal.throwIfAborted()
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (signal.aborted) { stream.getTracks().forEach(track => track.stop()); return }
      this.mic = stream
      this.onMicrophone(stream)
      this.log('microphone.ready')
      await this.context.audioWorklet.addModule('/gemini-microphone.js')
      signal.throwIfAborted()
      const token = await geminiPost('session', { voice: this.voice }, signal)
      signal.throwIfAborted()
      if (typeof token.name !== 'string' || !token.name.startsWith('auth_tokens/')) throw Error('Gemini 握手响应无效。')
      const socket = this.socket = new WebSocket(socketEndpoint + '?access_token=' + encodeURIComponent(token.name))
      socket.binaryType = 'arraybuffer'
      socket.onopen = () => this.send({ setup: { model: 'models/gemini-4-live' } })
      socket.onerror = () => this.finish('Gemini 语音连接失败。', 'socket_error')
      socket.onclose = () => this.finish('Gemini 语音连接已断开。', 'socket_closed')
      socket.onmessage = ({ data }) => {
        try { this.onMessage(JSON.parse(typeof data === 'string' ? data : new TextDecoder().decode(data))) }
        catch { this.finish('Gemini 语音事件无效。', 'invalid_event') }
      }
    } catch (error) { this.finish(error instanceof Error ? error.message : 'Gemini 语音连接失败。', 'connect_error') }
  }

  private send(value: Payload) {
    if (!this.abort.signal.aborted && this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(value))
  }

  private captureAudio() {
    this.capture = new AudioWorkletNode(this.context, 'gemini-microphone', { numberOfOutputs: 0 })
    this.capture.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => {
      const socket = this.socket
      if (!socket || !this.connected) return
      if (socket.bufferedAmount > 256 * 1024) { this.finish('语音网络发送积压，通话已结束。', 'audio_backpressure'); return }
      const audio = btoa(String.fromCharCode(...new Uint8Array(data)))
      this.send({ realtimeInput: { audio: { data: audio, mimeType: 'audio/pcm;rate=16000' } } })
    }
    this.source = this.context.createMediaStreamSource(this.mic!)
    this.source.connect(this.capture)
  }

  private play(data: string, rate: number) {
    const binary = atob(data)
    if (!binary.length) return
    if (binary.length % 2 || !Number.isFinite(rate) || rate < 8000 || rate > 96000) throw Error('Invalid PCM audio')
    const buffer = this.context.createBuffer(1, binary.length / 2, rate)
    const samples = buffer.getChannelData(0)
    for (let i = 0; i < samples.length; i++) {
      const word = binary.charCodeAt(i * 2) | (binary.charCodeAt(i * 2 + 1) << 8)
      samples[i] = (word >= 32768 ? word - 65536 : word) / 32768
    }
    const source = this.context.createBufferSource()
    source.buffer = buffer
    source.connect(this.context.destination)
    source.onended = () => { source.disconnect(); this.playback.delete(source) }
    this.playback.add(source)
    this.audioEnd = Math.max(this.audioEnd, this.context.currentTime)
    source.start(this.audioEnd)
    this.audioEnd += buffer.duration
  }

  private stopPlayback() {
    for (const source of this.playback) source.stop()
    this.playback.clear()
    this.audioEnd = 0
  }

  private onMessage(message: Payload) {
    if (this.abort.signal.aborted) return
    if (message.error) { this.finish('Gemini 返回错误，请检查模型权限与音色设置。', 'provider_error'); return }
    if (message.setupComplete && !this.connected) {
      clearTimeout(this.timer)
      this.captureAudio()
      this.connected = true
      this.log('call.connected')
      this.update('connected', 'Gemini 语音通话中')
    }
    if (!this.connected) return
    const content = message.serverContent
    if (object(content)) {
      if (content.interrupted) this.stopPlayback()
      const input = content.inputTranscription
      if (object(input) && typeof input.text === 'string' && input.text) {
        if (this.utteranceEnded || performance.now() - this.inputAt > 2000) this.transcript = ''
        this.utteranceEnded = false
        this.inputRevision++
        this.inputAt = performance.now()
        this.transcript += input.text
        if (this.transcript.length > 4000) this.transcript = '[oversized]'
        this.log('input_transcript.delta')
      }
      if ((object(input) && input.finished) || content.turnComplete || content.outputTranscription) this.utteranceEnded = true
      if (content.outputTranscription) this.log('output_transcript.delta')
      if (!content.interrupted && object(content.modelTurn) && Array.isArray(content.modelTurn.parts)) {
        for (const part of content.modelTurn.parts) {
          const audio = part.inlineData
          if (typeof audio?.data === 'string' && /^audio\/pcm\b/i.test(audio.mimeType))
            this.play(audio.data, Number(/rate=(\d+)/i.exec(audio.mimeType)?.[1] ?? 24000))
        }
      }
    }
    const cancellation = message.toolCallCancellation
    if (object(cancellation) && Array.isArray(cancellation.ids)) {
      for (const id of cancellation.ids) {
        if (typeof id !== 'string') continue
        this.seen.add(id)
        this.pending.get(id)?.abort()
        this.pending.delete(id)
      }
    }
    const toolCall = message.toolCall
    if (object(toolCall) && Array.isArray(toolCall.functionCalls))
      for (const call of toolCall.functionCalls) {
        if (object(call)) void this.delegate(call, toolCall.functionCalls.length === 1)
      }
  }

  private async delegate(call: Payload, single: boolean) {
    const id = call.id
    if (typeof id !== 'string' || !id || this.seen.has(id)) return
    this.seen.add(id)
    const work = new AbortController()
    this.pending.set(id, work)
    const respond = (response: Payload) => {
      if (!work.signal.aborted) this.send({ toolResponse: { functionResponses: [{ id, name: call.name, response, scheduling: 'WHEN_IDLE' }] } })
    }
    const revision = this.inputRevision
    const views = performance.now() - this.inputAt <= 30000 ? requestedCameras(this.transcript) : []
    this.transcript = ''
    let available = true
    try {
      if (!single || call.name !== 'delegate' || !object(call.args) || typeof call.args.request !== 'string' ||
          !call.args.request.trim() || call.args.request.length > 4000) throw Error('语音委托参数无效。')
      this.log('delegation.created')
      const result = await neonDelegate(call.args.request, id, this.session, work.signal, async () => {
        if (!available || !views.length || revision !== this.inputRevision) throw Error('本轮没有明确的看图请求。')
        available = false
        const frames = await this.session.cameraFrames(views, work.signal)
        work.signal.throwIfAborted()
        if (revision !== this.inputRevision) throw Error('语音输入已变化，未发送画面。')
        return frames
      }, message => {
        respond({ result: message })
        this.pending.delete(id)
      })
      // An accepted RC operation will answer this non-blocking call once, on its final receipt.
      if (result.background && !work.signal.aborted) return
      respond({ result: result.text })
    } catch (error) { respond({ error: error instanceof Error ? error.message : 'Neon 委托失败。' }) }
    this.pending.delete(id)
  }

  close() { this.finish('语音通话已结束。', 'hangup') }
  dispose() { this.finish('语音通话已结束。', 'page_closed') }

  private finish(message: string, reason: string) {
    if (this.abort.signal.aborted) return
    this.abort.abort()
    this.connected = false
    clearTimeout(this.timer)
    for (const work of this.pending.values()) work.abort()
    this.pending.clear()
    this.stopPlayback()
    this.source?.disconnect()
    this.capture?.port.close()
    this.capture?.disconnect()
    this.mic?.getTracks().forEach(track => track.stop())
    this.socket?.close()
    this.log('call.ended', { reason })
    this.update('ended', message)
  }
}
