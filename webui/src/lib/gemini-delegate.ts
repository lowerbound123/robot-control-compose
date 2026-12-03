import { object } from './agent-capabilities'
import { compactToolResult, MAX_TOOL_CALLS } from './agent-prompt'
import type { CameraFrame } from './camera-request'
import type { Payload } from './commands'
import type { LiveSession } from './live-call'
import { audit } from './session-log'

export async function geminiPost(action: 'session' | 'delegate' | 'voices', input: Payload, signal: AbortSignal) {
  const response = await fetch('/ai/live/gemini/' + action, {
    method: 'POST', mode: 'same-origin', credentials: 'omit', redirect: 'error', signal,
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input),
  })
  if (!response.ok) throw Error(`Gemini 服务返回 HTTP ${response.status}。`)
  return response.json()
}

const toolNames = ['robot_status', 'change_task', 'mcp_catalog', 'mcp_call', 'camera_snapshot', 'background_status']

// Keep Google's original model parts, including thought signatures, for subsequent tool turns.
export async function neonDelegate(request: string, id: string, session: LiveSession, signal: AbortSignal,
  readFrames: () => Promise<CameraFrame[]>, notify: (message: string) => void): Promise<{ text?: string; background?: boolean }> {
  const contents: Payload[] = [{ role: 'user', parts: [{ text: request }] }]
  const seen = new Set<string>()
  for (let round = 0; round <= MAX_TOOL_CALLS; round++) {
    signal.throwIfAborted()
    const done = session.beginReasoning()
    let candidate
    try {
      const reply = await geminiPost('delegate', { contents }, signal)
      candidate = reply.candidates?.[0]
      signal.throwIfAborted()
      if (candidate?.finishReason !== 'STOP' || !Array.isArray(candidate.content?.parts))
        throw Error('Neon 未返回完整答复。')
      done('succeeded')
    } catch (error) { done(signal.aborted ? 'cancelled' : 'failed'); throw error }
    const parts: Payload[] = candidate.content.parts
    const calls = parts.filter(p => p.functionCall !== undefined)
    if (!calls.length) {
      const text = parts.filter(p => !p.thought && typeof p.text === 'string').map(p => p.text).join('').trim()
      if (!text) throw Error('Neon 返回了空答复。')
      return { text }
    }
    const call = calls[0].functionCall
    if (round === MAX_TOOL_CALLS || calls.length !== 1 || !object(call) ||
        typeof call.name !== 'string' || !toolNames.includes(call.name) || !object(call.args ?? {}))
      throw Error('Neon 工具调用无效或超出上限。')
    if (typeof call.id === 'string') {
      if (seen.has(call.id)) throw Error('Neon 返回重复的工具调用。')
      seen.add(call.id)
    }
    audit(session.audit, 'live.tool.called', { tool: call.name })
    let result: Payload
    const responseParts: Payload[] = []
    try {
      if (call.name === 'camera_snapshot') {
        if (Object.keys(call.args ?? {}).length) throw Error('快照参数无效。')
        const frames = await readFrames()
        result = { status: 'captured', cameras: frames.map(f => ({ camera: f.camera, image: { $ref: f.camera + '.jpg' } })) }
        for (const frame of frames) {
          const jpegPrefix = 'data:image/jpeg;base64,'
          if (!frame.url.startsWith(jpegPrefix)) throw Error('快照格式无效。')
          responseParts.push({ inlineData: { mimeType: 'image/jpeg', displayName: frame.camera + '.jpg',
            data: frame.url.slice(jpegPrefix.length) } })
        }
      } else {
        result = await session.run(call.name, call.args ?? {}, signal, id, notify)
      }
      audit(session.audit, 'live.tool.finished', { tool: call.name, status: result.background ? 'accepted' : 'succeeded' })
    } catch (error) {
      audit(session.audit, 'live.tool.finished', { tool: call.name, status: signal.aborted ? 'cancelled' : 'failed' })
      throw error
    }
    if (result.background) return { background: true }
    const functionResponse = { name: call.name, ...(call.id ? { id: call.id } : {}), response: compactToolResult(result),
      ...(responseParts.length ? { parts: responseParts } : {}) }
    contents.push(candidate.content, { role: 'user', parts: [{ functionResponse }] })
  }
  throw Error('Neon 已达到工具调用上限。')
}
