"""Exercise the production njs/NGINX Live handshake using only container loopback."""
import json
import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize('provider', ['openai', 'deepseek'])
def test_live_session_proxy(tmp_path, provider):
    image = os.environ.get('RC_WEBUI_TEST_IMAGE')
    if not image:
        pytest.skip('set RC_WEBUI_TEST_IMAGE for the production Live proxy simulation')
    webui = Path(__file__).resolve().parents[1] / 'webui'
    config = {'provider': provider, 'llm': provider == 'deepseek', 'model': 'test-model',
              'api_key': 'text-only', 'openai_api_key': 'offline-test-only', 'gemini_api_key': 'offline-google',
              'live': ['openai', 'gemini']}
    (tmp_path / 'config.json').write_text(json.dumps(config))
    (tmp_path / 'mock.mjs').write_text("""
function session(r) {
    const body = JSON.parse(r.requestText);
    const s = body.session;
    if (r.headersIn.Authorization !== 'Bearer offline-test-only' || s.model !== 'gpt-live-1.1'
        || s.audio.output.voice !== 'cedar' || !s.instructions.includes('英文') || !s.delegation.responses.instructions.includes('英文')
        || body.transport.sdp !== 'v=0\\r\\nmock-offer') { r.return(400); return }
    r.return(201, '{"session":{"id":"live_mock"},"transport":{"type":"webrtc","sdp":"mock-answer"}}');
}
function google(r) {
    if (r.headersIn['x-goog-api-key'] !== 'offline-google' || r.headersIn.Authorization) { r.return(403); return }
    if (r.uri === '/google/voices' && r.method === 'GET' && !r.requestText && r.args.type === 'prebuilt' && r.args.page_token === 'next') {
        r.return(200, '{"voices":[{"type":"prebuilt","id":"Puck"}]}'); return
    }
    const body = JSON.parse(r.requestText);
    if (r.uri === '/google/auth_tokens' && body.uses === 1 && body.bidiGenerateContentSetup.generationConfig.speechConfig.voiceConfig.prebuiltVoiceConfig.voiceName === 'Puck') {
        r.return(200, '{"name":"auth_tokens/offline"}'); return
    }
    if (r.uri === '/google/models/gemini-4-neon:generateContent' && body.tools[0].functionDeclarations[0].name === 'background_status') {
        r.return(200, '{"candidates":[]}'); return
    }
    r.return(400);
}
export default {session, google};
""")
    (tmp_path / 'run.sh').write_text("""
set -eu
umask 077
njs -m /etc/nginx/webui/render-config.mjs
sed -i 's@https://api.openai.com/v1/live/sessions@http://127.0.0.1:8081/mock@' /tmp/webui-ai.conf
sed -i 's@https://generativelanguage.googleapis.com/v1beta/@http://127.0.0.1:8081/google/@g' /tmp/webui-ai.conf
envsubst '${RC_MCP_AUTHORIZATION}' < /etc/nginx/rc.conf.template | sed '/^http {/a\\
    js_import mock from /fixture/mock.mjs;\\
    server {listen 127.0.0.1:8081; location = /mock {js_content mock.session;} location /google/ {js_content mock.google;} }
' > /tmp/nginx.conf
nginx -c /tmp/nginx.conf
wget -qO- http://127.0.0.1:8080/config.json
if [ "$1" = deepseek ]; then
    for route in session gemini/session gemini/voices gemini/delegate; do
        if wget -SO /dev/null --header 'Content-Type: application/json' --post-data='{}' "http://127.0.0.1:8080/ai/live/$route" 2>/tmp/status; then exit 1; fi
        grep -q '404 Not Found' /tmp/status
    done
    exit 0
fi
wget -qO- --header 'Content-Type: application/json' --post-data='{"sdp":"v=0\\r\\nmock-offer","voice":"cedar"}' http://127.0.0.1:8080/ai/live/session
for pair in 'session {"voice":"Puck"}' 'voices {"page":"next"}' 'delegate {"contents":[{"role":"user","parts":[{"text":"hello"}]}]}'; do
    wget -qO- --header 'Content-Type: application/json' --post-data="${pair#* }" "http://127.0.0.1:8080/ai/live/gemini/${pair%% *}"
done
if wget -qO- --header 'Content-Type: application/json' --post-data='{"sdp":"bad","session":{}}' http://127.0.0.1:8080/ai/live/session; then exit 1; fi
if wget -qO- http://127.0.0.1:8080/_webui_live_session; then exit 1; fi
""")
    mounts = [(tmp_path, '/fixture'), (webui / 'nginx.conf.template', '/etc/nginx/rc.conf.template')]
    mounts += [(webui / name, '/etc/nginx/webui/' + name)
               for name in ('render-config.mjs', 'server-config.mjs', 'live-session.mjs', 'live-presets.mjs')]
    command = ['docker', 'run', '--rm', '--network', 'none', '--read-only',
               '--tmpfs', '/tmp:rw,mode=1777', '--user', f'{os.getuid()}:{os.getgid()}',
               '-e', 'OPENAI_API_KEY=ignored-env-openai', '-e', 'GEMINI_API_KEY=ignored-env-google', '-e', 'RC_WEBUI_CONFIG_PATH=/fixture/config.json']
    for source, target in mounts:
        command.extend(['--mount', f'type=bind,source={source},target={target},readonly'])
    run = subprocess.run([*command, '--entrypoint', 'sh', image, '/fixture/run.sh', provider],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    for key in ('text-only', 'offline-test-only', 'offline-google', 'ignored-env'):
        assert key not in run.stdout + run.stderr
    if provider == 'deepseek':
        public = json.loads(run.stdout)
        assert public['enabled'] and 'live' not in public and 'live_providers' not in public
        return
    assert '"live":true' in run.stdout and '"sdp":"mock-answer"' in run.stdout
    assert 'auth_tokens/offline' in run.stdout and '"voices":["Puck"]' in run.stdout
    assert '"candidates":[]' in run.stdout
