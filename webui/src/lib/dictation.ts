import { onBeforeUnmount, ref, type Ref } from 'vue'

// The DOM library includes recognition results but not the browser-specific recognizer.
interface Recognizer {
  lang: string
  continuous: boolean
  interimResults: boolean
  onstart: (() => void) | null
  onresult: ((event: { results: SpeechRecognitionResultList }) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void
  stop(): void
  abort(): void
}
type SpeechWindow = Window & {
  SpeechRecognition?: new () => Recognizer
  webkitSpeechRecognition?: new () => Recognizer
}

const errors: Record<string, string> = {
  'not-allowed': '请允许使用麦克风后重试。',
  'service-not-allowed': '浏览器未允许使用语音识别服务。',
  'audio-capture': '无法使用麦克风，请检查输入设备。',
  'no-speech': '没有识别到语音，可以重新听写。',
  'language-not-supported': '当前浏览器的识别服务不支持中文。',
  network: '无法连接浏览器的语音识别服务，可以重试或键入文字。',
}

export function useDictation(input: Ref<string>, maxLength: number) {
  const phase = ref<'idle' | 'starting' | 'listening' | 'stopping'>('idle')
  const notice = ref('')
  let recognition: Recognizer | null = null
  let confirmedDraft = ''
  let stopTimer: ReturnType<typeof setTimeout> | undefined

  function finish(abort: boolean) {
    const session = recognition
    if (!session) return
    recognition = null
    clearTimeout(stopTimer)
    session.onstart = session.onend = session.onresult = session.onerror = null
    input.value = confirmedDraft
    phase.value = 'idle'
    if (abort) session.abort()
  }
  function cancel() { finish(true) }
  window.addEventListener('pagehide', cancel)
  onBeforeUnmount(() => { window.removeEventListener('pagehide', cancel); cancel() })

  function toggle(textarea: HTMLTextAreaElement | undefined) {
    if (phase.value === 'starting') { cancel(); return }
    if (recognition) {
      if (phase.value === 'stopping') return
      phase.value = 'stopping'
      // Give the service time to return the final result after stop().
      stopTimer = setTimeout(() => { notice.value = '听写已结束，已保留确认的文字。'; cancel() }, 5000)
      try { recognition.stop() } catch { cancel() }
      return
    }
    const browser = window as SpeechWindow
    const Recognition = browser.SpeechRecognition ?? browser.webkitSpeechRecognition
    notice.value = ''
    if (!Recognition) { notice.value = '当前浏览器不支持语音识别，请使用支持中文听写的浏览器或键入文字。'; return }

    const original = input.value
    const before = original.slice(0, textarea?.selectionStart ?? original.length)
    const after = original.slice(textarea?.selectionEnd ?? original.length)
    confirmedDraft = original
    try {
      const session = new Recognition()
      recognition = session
      phase.value = 'starting'
      session.lang = 'zh-CN'
      session.continuous = true
      session.interimResults = true
      session.onstart = () => { if (recognition === session && phase.value === 'starting') phase.value = 'listening' }
      session.onresult = ({ results }) => {
        if (recognition !== session) return
        // results is the entire session. Interim hypotheses may change or disappear.
        let final = '', interim = ''
        for (const result of Array.from(results)) {
          if (result.isFinal) final += result[0].transcript
          else interim += result[0].transcript
        }
        if (final && before.length + final.length + after.length > maxLength) {
          notice.value = `听写结果超过 ${maxLength} 字，已保留此前确认的草稿。`
          cancel()
          return
        }
        confirmedDraft = final ? before + final + after : original
        input.value = interim && before.length + final.length + interim.length + after.length <= maxLength
          ? before + final + interim + after : confirmedDraft
      }
      session.onerror = ({ error }) => {
        if (recognition !== session) return
        notice.value = errors[error] ?? '听写中断，可以重试或键入文字。'
        finish(true)
      }
      session.onend = () => { if (recognition === session) finish(false) }
      session.start()
    } catch {
      notice.value = '无法开始听写，请检查浏览器和麦克风权限。'
      cancel()
    }
  }

  return { phase, notice, toggle }
}
