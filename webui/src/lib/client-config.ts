export type Effort = 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
export type LiveProvider = 'openai' | 'gemini'
export type ApiConfig = { live?: boolean; live_providers?: LiveProvider[]; llm: boolean; enabled: boolean; model: string; timeout_s: number; effort?: Effort | null }

export function readConfig(value: unknown): ApiConfig {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw Error('config.json 必须是 JSON 对象。')
  const config = value as Record<string, unknown>
  if (Object.keys(config).some(key => !['llm', 'enabled', 'model', 'timeout_s', 'effort', 'live', 'live_providers'].includes(key))
    || (config.live_providers !== undefined && (config.live !== true || !Array.isArray(config.live_providers) ||
      !config.live_providers.length || config.live_providers.some((p, i, all) => !['openai', 'gemini'].includes(p) || all.indexOf(p) !== i)))
    || (config.live !== undefined && typeof config.live !== 'boolean')
    || (config.effort != null && (typeof config.effort !== 'string' || !['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'].includes(config.effort)))
    || (config.llm !== undefined && typeof config.llm !== 'boolean')
    || typeof config.enabled !== 'boolean' || typeof config.model !== 'string'
    || (config.enabled && !config.model.trim())
    || typeof config.timeout_s !== 'number' || !Number.isFinite(config.timeout_s) || config.timeout_s <= 0 || config.timeout_s > 120) {
    throw Error('AI 公共配置需要 enabled、model、0～120 秒的 timeout_s 以及有效的 effort，请检查 WebUI 服务。')
  }
  return { ...config, llm: config.llm ?? true, effort: config.effort ?? null } as ApiConfig
}
