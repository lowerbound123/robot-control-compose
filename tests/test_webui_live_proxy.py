"""Exercise the production njs/NGINX Live handshake using only container loopback."""
import json
import os
from pathlib import Path
import subprocess

import pytest


def test_live_session_proxy(tmp_path):
    image = os.environ.get('RC_WEBUI_TEST_IMAGE')
    if not image:
        pytest.skip('set RC_WEBUI_TEST_IMAGE for the production Live proxy simulation')
    webui = Path(__file__).resolve().parents[1] / 'webui'
    (tmp_path / 'config.json').write_text(json.dumps({'llm': False, 'live': True}))
    (tmp_path / 'mock.mjs').write_text("""
function session(r) {
    const body = JSON.parse(r.requestText);
    const s = body.session;
    if (r.headersIn.Authorization !== 'Bearer offline-test-only' || s.model !== 'gpt-live-1.1'
        || !s.instructions.includes('英文') || !s.delegation.responses.instructions.includes('英文')
        || body.transport.sdp !== 'v=0\\r\\nmock-offer') { r.return(400); return }
    r.return(201, '{"session":{"id":"live_mock"},"transport":{"type":"webrtc","sdp":"mock-answer"}}');
}
export default {session};
""")
    (tmp_path / 'run.sh').write_text("""
set -eu
umask 077
njs -m /etc/nginx/webui/render-config.mjs
sed -i 's@https://api.openai.com/v1/live/sessions@http://127.0.0.1:8081/mock@' /tmp/webui-ai.conf
envsubst '${RC_MCP_AUTHORIZATION}' < /etc/nginx/rc.conf.template | sed '/^http {/a\\
    js_import mock from /fixture/mock.mjs;\\
    server {listen 127.0.0.1:8081; location = /mock {js_content mock.session;} }
' > /tmp/nginx.conf
nginx -c /tmp/nginx.conf
wget -qO- http://127.0.0.1:8080/config.json
wget -qO- --header 'Content-Type: application/json' --post-data='{"sdp":"v=0\\r\\nmock-offer"}' http://127.0.0.1:8080/ai/live/session
if wget -qO- --header 'Content-Type: application/json' --post-data='{"sdp":"bad","session":{}}' http://127.0.0.1:8080/ai/live/session; then exit 1; fi
if wget -qO- http://127.0.0.1:8080/_webui_live_session; then exit 1; fi
""")
    mounts = [(tmp_path, '/fixture'), (webui / 'nginx.conf.template', '/etc/nginx/rc.conf.template')]
    mounts += [(webui / name, '/etc/nginx/webui/' + name)
               for name in ('render-config.mjs', 'server-config.mjs', 'live-session.mjs')]
    command = ['docker', 'run', '--rm', '--network', 'none', '--read-only',
               '--tmpfs', '/tmp:rw,mode=1777', '--user', f'{os.getuid()}:{os.getgid()}',
               '-e', 'OPENAI_API_KEY=offline-test-only', '-e', 'RC_WEBUI_CONFIG_PATH=/fixture/config.json']
    for source, target in mounts:
        command.extend(['--mount', f'type=bind,source={source},target={target},readonly'])
    run = subprocess.run([*command, '--entrypoint', 'sh', image, '/fixture/run.sh'],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    assert '"live":true' in run.stdout and '"sdp":"mock-answer"' in run.stdout
    assert 'offline-test-only' not in run.stdout
