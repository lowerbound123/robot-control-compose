// Used by the production njs handler and the Vite proxy. The browser supplies only SDP.
const taskInstructions = '用户用中文修改机器人任务时，必须把任务内容忠实翻译成英文，实际执行只提交英文任务文本，' +
  '保留左右手、物体、颜色、顺序、数量、单位和否定约束。实例 ID 原样保留。对用户用中文回复。'

function buildOffer(input) {
  if (!input || typeof input.sdp !== 'string' || !/^v=0\r?\n/.test(input.sdp) ||
      input.sdp.length > 64000 || Object.keys(input).length !== 1) throw Error('Invalid SDP offer')
  return {
    transport: { type: 'webrtc', sdp: input.sdp },
    session: {
      model: 'gpt-live-1.1',
      instructions: '你是机器人的中文语音助手。当前状态和任务修改都必须委托给后台。' + taskInstructions +
        '只在后台回执确认后报告任务修改成功。任务描述更新后保持暂停。',
      client: { data_channel: { allowed_client_events: ['response.item.create', 'response.create', 'session.close'] } },
      delegation: { type: 'responses', responses: {
        model: 'gpt-6-luna', parallel_tool_calls: false,
        instructions: taskInstructions + '先用 robot_status 检查当前实例。只有用户明确要求修改任务时才调用 change_task。' +
          '只有一个支持切换任务的实例时可以使用该实例，有多个且目标不明确时先用中文询问。' +
          'English example: 用左手拿起红色杯子 → Pick up the red cup with the left hand. ' +
          '收到错误后停止，按实际回执说明结果。不得把任务已设置说成机器人已执行完毕。',
        tools: [
          { type: 'function', name: 'robot_status', description: 'Read current robot state, control owner and loaded policy instances.',
            parameters: { type: 'object', properties: {}, required: [], additionalProperties: false }, strict: true },
          { type: 'function', name: 'change_task', description: 'Set the specified loaded policy instance task to the English instruction.',
            parameters: { type: 'object', properties: {
              instance_id: { type: 'string', description: 'Exact instance ID from robot_status.' },
              task_english: { type: 'string', description: 'Faithful English translation of the requested robot task.' },
            }, required: ['instance_id', 'task_english'], additionalProperties: false }, strict: true },
        ],
      } },
    },
  }
}

async function create(r) {
  let body
  try { body = JSON.stringify(buildOffer(JSON.parse(r.requestText))) }
  catch (_) { r.return(400, '{"error":"Invalid SDP offer"}'); return }
  try {
    const reply = await r.subrequest('/_webui_live_session', { method: 'POST', body })
    if (reply.status === 201) r.return(201, reply.responseText)
    else r.return(reply.status >= 400 ? reply.status : 502, '{"error":"Live session creation failed"}')
  } catch (_) { r.return(502, '{"error":"Live session creation failed"}') }
}

export default { buildOffer, create }
