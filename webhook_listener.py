"""
GitHub push webhook -> runs deploy.sh.

Deployment notes:
- Binds to 127.0.0.1:5000 by default. Do not expose it directly; put it
  behind the existing reverse proxy (nginx/Caddy) over HTTPS, e.g.
      location /webhook { proxy_pass http://127.0.0.1:5000/webhook; }
  Override with WEBHOOK_HOST / WEBHOOK_PORT only if you know why.
- WEBHOOK_SECRET must match the secret configured in the GitHub webhook.
- DEPLOY_REFS (optional) is a comma-separated list of refs that trigger a
  deploy; default: refs/heads/main,refs/heads/master.
- The deploy runs in a background thread so GitHub gets a 202 immediately.
  Only one deploy runs at a time; pushes that arrive during a deploy trigger
  exactly one more deploy once the current one finishes.
"""
import hmac
import json
import logging
import os
import subprocess
import sys
import threading

from flask import Flask, request, abort

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('webhook_listener')

app = Flask(__name__)

# Must match the secret set in the GitHub webhook settings.
WEBHOOK_SECRET = os.environ.get('WEBHOOK_SECRET', '')
if not WEBHOOK_SECRET:
    sys.exit('WEBHOOK_SECRET environment variable is required.')

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEPLOYMENT_SCRIPT_PATH = os.path.join(BASE_DIR, 'deploy.sh')

DEPLOY_REFS = frozenset(
    ref.strip()
    for ref in os.environ.get('DEPLOY_REFS', 'refs/heads/main,refs/heads/master').split(',')
    if ref.strip()
)

_state_lock = threading.Lock()
_deploy_running = False
_deploy_pending = False


def is_valid_signature(signature, payload):
    if not signature:
        log.warning('Signature missing')
        return False

    expected_signature = 'sha256=' + hmac.new(
        WEBHOOK_SECRET.encode('utf-8'), payload, 'sha256'
    ).hexdigest()
    return hmac.compare_digest(expected_signature, signature)


def _run_deploy_once():
    log.info('Running %s', DEPLOYMENT_SCRIPT_PATH)
    try:
        result = subprocess.run(
            ['bash', DEPLOYMENT_SCRIPT_PATH],
            cwd=BASE_DIR,
            check=True,
            text=True,
            capture_output=True,
        )
        log.info('Deployment finished successfully.\n%s', result.stdout[-4000:])
    except subprocess.CalledProcessError as exc:
        log.error('Deployment failed (exit %s).\n%s', exc.returncode, (exc.stderr or '')[-4000:])
    except OSError as exc:
        log.error('Could not start deployment: %s', exc)


def _deploy_worker():
    global _deploy_running, _deploy_pending
    while True:
        _run_deploy_once()
        with _state_lock:
            if _deploy_pending:
                _deploy_pending = False
                continue
            _deploy_running = False
            return


def trigger_deploy():
    """Start a deploy in the background. Returns False if one was only queued."""
    global _deploy_running, _deploy_pending
    with _state_lock:
        if _deploy_running:
            _deploy_pending = True
            return False
        _deploy_running = True
    threading.Thread(target=_deploy_worker, name='deploy', daemon=True).start()
    return True


def _parse_payload():
    data = request.get_json(silent=True)
    if data is None and request.form.get('payload'):
        # GitHub "application/x-www-form-urlencoded" content type.
        try:
            data = json.loads(request.form['payload'])
        except ValueError:
            data = None
    return data if isinstance(data, dict) else None


@app.route('/webhook', methods=['POST'])
def webhook():
    """The main webhook endpoint."""
    signature = request.headers.get('X-Hub-Signature-256')
    if not is_valid_signature(signature, request.get_data()):
        abort(403, 'Invalid signature.')

    event = request.headers.get('X-GitHub-Event', '')
    if event == 'ping':
        return 'pong', 200
    if event != 'push':
        return f'Event {event!r} ignored.', 200

    payload = _parse_payload()
    if payload is None:
        abort(400, 'Invalid JSON payload.')

    ref = payload.get('ref', '')
    if ref not in DEPLOY_REFS:
        log.info('Ignoring push to %s', ref)
        return 'Push to non-deploy branch ignored.', 200

    if trigger_deploy():
        log.info('Push to %s received, deployment started.', ref)
        return 'Deployment started.', 202
    log.info('Push to %s received, deployment queued after the running one.', ref)
    return 'Deployment queued.', 202


if __name__ == '__main__':
    # Flask's built-in server; keep it on localhost behind the reverse proxy.
    app.run(
        host=os.environ.get('WEBHOOK_HOST', '127.0.0.1'),
        port=int(os.environ.get('WEBHOOK_PORT', '5000')),
    )
