import { describe, expect, it } from 'vitest'
import { requestedCameras } from '../src/lib/camera-request'

describe('explicit camera requests', () => {
  it.each<[string, string[]]>([
    ['Sage，看看头部相机画面', ['head']],
    ['我想看一下左腕和右腕的画面', ['left_wrist', 'right_wrist']],
    ['看看三路相机画面', ['left_wrist', 'head', 'right_wrist']],
    ['请看图', ['head']],
    ['看看头部相机画面，不要移动机器人', ['head']],
    ['右腕摄像头里有什么？', ['right_wrist']],
    ['Please show me the left wrist camera image.', ['left_wrist']],
  ])('%s selects only its requested views', (text, expected) => expect(requestedCameras(text)).toEqual(expected))
  it.each(['现在谁有控制权？', '相机有哪些？', '看看相机连接状态', '不要看图，告诉我当前策略',
    '看看相机画面，不过不上传', '如果我说看看相机呢？', '这句话“看看头部相机画面”是什么意思？',
    'show me the camera settings', "don't show me the camera"])('%s does not capture', text => expect(requestedCameras(text)).toEqual([]))
})
