import { cameras, type CameraId } from './camera/types'

export type CameraFrame = { camera: CameraId; url: string }

// Only a direct request in the current user's text can authorize a snapshot.
// A generic request uses the head camera; other views must be named.
export function requestedCameras(input: string): CameraId[] {
  const text = input.trim().toLowerCase().replace(/([\u3400-\u9fff])\s+(?=[\u3400-\u9fff])/g, '$1')
  const permissionText = text.replace(/不要(?:移动(?:机器人|机械臂)?|运动|动机械臂|动机器人)/g, '')
  if (/[“”「」『』"‘’]/.test(text)
    || /不要|不用|不许|不想|不能|不必|不应|不需要|不(?:发|传|上[传载]|看|同意|允许|授权|共享)|禁止|勿|别|先不|无需|取消|本地处理|仅在本地|如果|假设|要是|除非|是否可以/.test(permissionText)
    || /\b(?:not|never|without|unless|if|how to|local only|don't|cannot)\b/.test(text)) return []
  const request = text.replace(/^(?:(?:hey\s+)?sage|赛奇|赛格|塞奇)[，,：:\s]*/i, '').replace(/^(?:我想(?:要)?|请你?|麻烦你?|你可以)?\s*(?:帮我|给我)?\s*/, '')
  const target = '(?:左腕|右腕|左右腕|头部?|三路|全部|所有|和|、|的|\\s)*'
  const subject = '(?:相机|摄像头|镜头|图像|图片|画面|照片|图(?![表纸标解]))'
  const chinese = new RegExp('^(?:看一下|看一眼|看下|看看|看|查看|观察|描述|分析|拍一下|拍一张|发送)(?:现在的|当前的)?(' + target + ')' + subject + '(?:的?(?:图像|画面|照片))?')
  const question = new RegExp('^(' + target + ')' + subject + '(?:里|中|上|里边|里面|当中)(?:有|是|能看见|能看到|显示)')
  const english = /^(?:(?:can|could) you\s+)?(?:please\s+)?(?:look at|show me|inspect|describe|check|send me)\s+(?:the\s+)?((?:(?:left wrist|right wrist|head|all|three|and)\s+)*(?:cameras?(?:\s+(?:image|view|picture|snapshot))?|image|view|picture|snapshot))\b/
  const visualQuestion = request.match(question)
  const match = visualQuestion || request.match(chinese) || request.match(english)
  if (!match) return []
  // A question about camera configuration, permissions or connectivity is not a request for pixels.
  const rest = request.slice(match[0].length).trim()
  if (!visualQuestion) {
    const followup = rest.replace(/^[，,。.!！?？：:\s]+|[。.!！?？\s]+$/g, '')
    if (followup && !/^(?:吗|吧)$/.test(followup) && !/^(?:(?:告诉我|看看|描述)(?:里面|画面|图中|桌上|台上|机器人|物体)|(?:里|里面|中|上)(?:有|是|的|能看|显示)|不要(?:移动(?:机器人|机械臂)?|运动|动机械臂|动机器人)$)/.test(followup)) return []
  }
  if (/(?:配置|权限|连接|日志|代码|接口|按钮|设置|能否|命令|怎么用|什么意思|这句话|configuration|settings|permissions|connectivity|logs|code)/i.test(rest)) return []
  const named = match[1]
  if (/三路|全部|所有|\ball\b|\bthree\b/.test(named)) return cameras.map(view => view.camera)
  const selected: CameraId[] = []
  if (/左腕|左右腕|left wrist/.test(named)) selected.push('left_wrist')
  if (/头|head/.test(named)) selected.push('head')
  if (/右腕|左右腕|right wrist/.test(named)) selected.push('right_wrist')
  return selected.length ? selected : ['head']
}

// Each image is a separate WebRTC data-channel message. Some peers negotiate 64 KiB.
export async function liveImageMessage(frame: CameraFrame, maxBytes: number) {
  const item = (url: string) => ({ type: 'message', role: 'user', content: [
    { type: 'input_text', text: 'Camera: ' + frame.camera }, { type: 'input_image', image_url: url },
  ] })
  const fits = (url: string) => JSON.stringify({ type: 'response.item.create', item: item(url) }).length <= maxBytes
  if (fits(frame.url)) return item(frame.url)
  const image = new Image()
  image.src = frame.url
  await image.decode()
  const canvas = document.createElement('canvas')
  for (let width = Math.min(image.naturalWidth, 640); width >= 80; width = Math.floor(width / 2)) {
    canvas.width = width
    canvas.height = Math.max(1, Math.round(width * image.naturalHeight / image.naturalWidth))
    const context = canvas.getContext('2d')
    if (!context) break
    context.drawImage(image, 0, 0, canvas.width, canvas.height)
    const url = canvas.toDataURL('image/jpeg', .65)
    if (fits(url)) return item(url)
  }
  throw Error('相机快照超过当前语音连接的单条消息上限。')
}
