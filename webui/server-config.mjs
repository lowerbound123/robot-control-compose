// Shared by the njs startup renderer and Vite. Never imported by browser code.
function invalid() { throw Error('Invalid WebUI server API configuration') }

const OPENAI_CHAT_ENDPOINT = 'https://api.openai.com/v1/chat/completions'
const DEEPSEEK_CHAT_ENDPOINT = 'https://api.deepseek.com/chat/completions'

const GOOGLE_HOST = 'generativelanguage.googleapis.com'
const GOOGLE_API = 'https://' + GOOGLE_HOST + '/v1beta/'

function parseConfig(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || Object.keys(value).some(key => !['llm', 'provider', 'endpoint', 'model', 'api_key', 'openai_api_key', 'gemini_api_key', 'timeout_s', 'effort', 'live'].includes(key))) invalid()
  if (value.provider !== undefined && !['compatible', 'openai', 'gemini', 'deepseek'].includes(value.provider)) invalid()
  const gemini = value.provider === 'gemini'
  const openai = value.provider === 'openai'
  const deepseek = value.provider === 'deepseek'
  const official = openai || gemini || deepseek
  // The pinned njs CLI doesn't support object spread. Validate keys before
  // copying so Object.assign cannot interpret an untrusted __proto__ key.
  value = Object.assign(value.llm === false || official ? { llm: true, endpoint: '', model: gemini ? 'gemini-4-neon' : '', api_key: '', timeout_s: 30 }
    : { llm: true }, value)
  const openaiKey = value.openai_api_key === undefined ? '' : value.openai_api_key
  const geminiKey = value.gemini_api_key === undefined ? '' : value.gemini_api_key
  if ([value.api_key, openaiKey, geminiKey].some(key => typeof key !== 'string' || key.length > 8192 || !/^[A-Za-z0-9._~+/=-]*$/.test(key))) invalid()
  const effort = value.effort === undefined ? null : value.effort
  if (effort !== null && !['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'].includes(effort)) invalid()
  if (typeof value.llm !== 'boolean'
      || !['endpoint', 'model', 'api_key'].every(key => typeof value[key] === 'string')
      || typeof value.timeout_s !== 'number' || !Number.isFinite(value.timeout_s)
      || value.timeout_s <= 0 || value.timeout_s > 120
      || /[\x00-\x1f\x7f]/.test(value.model)) invalid()
  const providers = Array.isArray(value.live) ? value.live : value.live === true ? ['openai'] : []
  if (value.live !== undefined && typeof value.live !== 'boolean' && !Array.isArray(value.live)) invalid()
  if (providers.some((p, i) => !['openai', 'gemini'].includes(p) || providers.indexOf(p) !== i)) invalid()
  if (gemini && effort !== null && !['low', 'medium', 'high', 'xhigh'].includes(effort)) invalid()
  let endpoint = value.endpoint
  // The text key is scoped to the selected provider. An unrelated compatible
  // endpoint must never receive either provider's dedicated key.
  const apiKey = value.api_key || (openai ? openaiKey : gemini ? geminiKey : '')
  if (deepseek) {
    endpoint = endpoint || DEEPSEEK_CHAT_ENDPOINT
  } else if (openai || gemini) {
    const preset = gemini ? GOOGLE_API + 'openai/chat/completions' : OPENAI_CHAT_ENDPOINT
    if (endpoint && endpoint !== preset) invalid()
    endpoint = preset
  }
  let host = '', tls_name = ''
  if (endpoint) {
    // RFC3986 ASCII URI characters. No userinfo, fragment, whitespace or
    // backslashes; use percent-encoding for non-ASCII path/query characters.
    const match = /^(https?):\/\/(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::([0-9]+))?([/?][A-Za-z0-9\-._~%!$&'()*+,;=:@/?]*)?$/.exec(endpoint)
    if (!match || /%(?![0-9A-Fa-f]{2})/.test(endpoint)
        || (match[3] && !(Number(match[3]) >= 1 && Number(match[3]) <= 65535))) invalid()
    host = match[2] + (match[3] ? ':' + match[3] : '')
    tls_name = match[2].replace(/^\[|\]$/g, '')
    const path = match[4] || '/'
    endpoint = match[1] + '://' + host + (path[0] === '?' ? '/' : '') + path
  }
  // Older deployments selected DeepSeek through the generic compatible preset.
  const deepseekText = deepseek || (!official && (tls_name.toLowerCase().replace(/\.$/, '') === 'api.deepseek.com' ||
    /(?:^|\/)deepseek(?:$|[-_./:])/i.test(value.model.trim())))
  const liveKey = !deepseekText && providers.includes('openai') ? openaiKey || (openai ? apiKey : '') : ''
  const geminiLiveKey = !deepseekText && providers.includes('gemini') ? geminiKey || (gemini ? apiKey : '') : ''
  return { llm: value.llm, endpoint, model: value.model, api_key: apiKey, timeout_s: value.timeout_s, effort,
    live_key: liveKey, gemini_live_key: geminiLiveKey, enabled: value.llm && !!endpoint && !!value.model.trim() && (!official || !!apiKey), host, tls_name }
}

function publicConfig(config) {
  const result = { llm: config.llm, enabled: config.enabled, model: config.model, timeout_s: config.timeout_s, effort: config.effort }
  if (config.live_key || config.gemini_live_key) result.live = true
  if (config.gemini_live_key) result.live_providers = config.live_key ? ['openai', 'gemini'] : ['gemini']
  return result
}

function nginxQuote(text) {
  // Nginx's script compiler expands $ even after a configuration backslash.
  // Dynamic URI data must be percent-encoded before entering a quoted value.
  if (text.includes('$')) invalid()
  return '"' + text.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"'
}

function nginxLocation(config) {
  const timeout = Math.ceil(config.timeout_s * 1000) + 'ms'
  const errors = [], redirects = []
  // 499 is Nginx's internal client-abort code and is forbidden in error_page.
  for (let status = 400; status <= 599; status++) if (status !== 499) errors.push(status)
  for (let status = 300; status <= 399; status++) redirects.push(status)
  // Nginx verifies at most one intermediate CA by default. Let's Encrypt's
  // current Root YE hierarchy presents leaf + three CA certificates, so the
  // default depth rejects a valid chain with "unable to get local issuer
  // certificate" (502). Keep a small margin above the current chain length.
  function upstreamProxy(endpoint, host, tlsName, key, googleKey, query) {
    return `
    set $ai_endpoint ${nginxQuote(endpoint.replace(/\$/g, '%24'))};
    proxy_pass $ai_endpoint${query || ''};
    proxy_pass_request_headers off;
    proxy_set_header Host ${nginxQuote(host)};
    proxy_set_header Authorization ${nginxQuote(key ? 'Bearer ' + key : '')};
    ${googleKey ? 'proxy_set_header x-goog-api-key ' + nginxQuote(googleKey) + ';' : ''}
    proxy_set_header Content-Type application/json;
    proxy_set_header Accept "text/event-stream, application/json";
    proxy_set_header Accept-Encoding "";
    proxy_set_header Connection "";
    proxy_ssl_server_name on;
    proxy_ssl_name ${nginxQuote(tlsName)};
    proxy_ssl_verify on;
    proxy_ssl_verify_depth 4;
    proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
    proxy_connect_timeout ${timeout};
    proxy_send_timeout ${timeout};
    proxy_read_timeout ${timeout};
    proxy_next_upstream off;
    proxy_buffering off;
    gzip off;
    proxy_cache off;
    proxy_hide_header Set-Cookie;
    proxy_hide_header WWW-Authenticate;
    proxy_hide_header Location;
    proxy_intercept_errors on;`
  }
  const proxy = config.enabled ? upstreamProxy(config.endpoint, config.host, config.tls_name, config.api_key) : 'return 503;'
  return `location = /ai/chat/completions {
    client_max_body_size 4m;
    client_body_buffer_size 4m;
    default_type application/json;
    add_header Cache-Control "no-store" always;
    error_page ${errors.join(' ')} /_webui_ai_error.json;
    error_page ${redirects.join(' ')} =502 /_webui_ai_error.json;
    if ($request_method != POST) { return 405; }
    if ($webui_ai_request_origin != $webui_origin) { return 403; }
    if ($http_content_type !~* "^application/json(;.*)?$") { return 415; }
${proxy}
}
${config.live_key ? `
location = /ai/live/session {
    default_type application/json;
    add_header Cache-Control "no-store" always;
    if ($request_method != POST) { return 405; }
    if ($webui_ai_request_origin != $webui_origin) { return 403; }
    if ($http_content_type !~* "^application/json(;.*)?$") { return 415; }
    client_max_body_size 64k;
    client_body_buffer_size 64k;
    subrequest_output_buffer_size 128k;
    js_content live.create;
}
location = /_webui_live_session {
    internal;
    ${upstreamProxy('https://api.openai.com/v1/live/sessions', 'api.openai.com', 'api.openai.com', config.live_key)}
}` : ''}
${config.gemini_live_key ? ['session', 'delegate', 'voices'].map(action => {
    const suffix = { session: 'auth_tokens', delegate: 'models/gemini-4-neon:generateContent', voices: 'voices' }[action]
    const limit = action === 'delegate' ? '4m' : '8k'
    return `location = /ai/live/gemini/${action} {
    default_type application/json;
    add_header Cache-Control "no-store" always;
    if ($request_method != POST) { return 405; }
    if ($webui_ai_request_origin != $webui_origin) { return 403; }
    if ($http_content_type !~* "^application/json(;.*)?$") { return 415; }
    client_max_body_size ${limit};
    client_body_buffer_size ${limit};
    subrequest_output_buffer_size 512k;
    js_content live.gemini;
}
location = /_webui_gemini_${action} {
    internal;
    ${upstreamProxy(GOOGLE_API + suffix, GOOGLE_HOST, GOOGLE_HOST, '', config.gemini_live_key, action === 'voices' ? '?$args' : '')}
}`
  }).join('\n') : ''}
location /ai/ { return 404; }
location = /_webui_ai_error.json {
    internal;
    alias /tmp/webui-ai-error.json;
    default_type application/json;
    add_header Cache-Control "no-store" always;
}
`
}

function ipv4(value) {
  return /^(0|[1-9][0-9]{0,2})(\.(0|[1-9][0-9]{0,2})){3}$/.test(value)
    && value.split('.').every(part => Number(part) <= 255)
}

// RC uses plain HTTP. Keep the service hostname dynamic for Docker DNS, but
// resolve host-gateway from /etc/hosts: nginx's resolver does not consult it.
function rcUpstream(value, hosts) {
  // The pinned njs CLI does not support default function parameters.
  if (value === undefined) value = 'http://robot-control:4000'
  if (hosts === undefined) hosts = ''
  const reject = () => { throw Error('Invalid WebUI RC upstream') }
  if (typeof value !== 'string') reject()
  const match = /^http:\/\/([A-Za-z0-9.-]+):([0-9]+)$/.exec(value)
  if (!match || match[0] !== value || !(Number(match[2]) >= 1 && Number(match[2]) <= 65535)) reject()
  let host = match[1].toLowerCase()
  if (host.length > 253 || !host.split('.').every(label =>
    /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))) reject()
  if (/^[0-9.]+$/.test(host) && !ipv4(host)) reject()
  if (host === 'host.docker.internal') {
    const rows = hosts.split(/\r?\n/).map(line => line.split('#')[0].trim().split(/\s+/))
    const entry = rows.find(row => ipv4(row[0]) && row.slice(1).some(alias => alias.toLowerCase() === host))
    if (!entry) reject()
    host = entry[0]
  }
  return host + ':' + Number(match[2])
}

export default { parseConfig, publicConfig, nginxLocation, rcUpstream }
