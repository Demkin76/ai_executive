"""One approved sandbox utterance per meeting; no provider write retries."""
import base64
import hashlib
import hmac
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse
import httpx
from sqlalchemy import select
from .config import settings
from .integrations import config_for, NotConfigured, DeliveryUnknown
from .models import Action, MeetingSession, Usage

AVATAR = 'dd73ea75-1218-4ef3-92ce-606d5f7fbc0a'
API = 'https://api.liveavatar.com'


def configured():
    s = settings()
    if not (s.avatar_player_root and s.avatar_player_assets and s.encryption_key
            and s.avatar_player_base_url.startswith('https://')
            and Path(s.avatar_player_assets, 'index.html').is_file()
            and s.avatar_piper_model and Path(s.avatar_piper_model).is_file()):
        raise NotConfigured('Настройте серверный плеер LiveAvatar и локальную модель Piper')


def player_location(join):
    configured()
    s = settings()
    # Capability is separate for every profile and join; never serialized in API state.
    capability = hmac.new(s.encryption_key.encode(), (join.profile_id + ':' + join.id).encode(), hashlib.sha256).hexdigest()
    return Path(s.avatar_player_root) / capability, s.avatar_player_base_url.rstrip('/') + '/' + capability + '/avatar'


def write_session(directory, payload):
    temp = directory / 'session.next'
    temp.write_text(json.dumps(payload))
    temp.chmod(0o600)
    temp.replace(directory / 'session.json')


def prepare_player(join):
    directory, url = player_location(join)
    # A failed/uncertain join never resets a potentially active room.
    if directory.exists():
        raise NotConfigured('Плеер уже подготовлен. Проверьте предыдущий вход; для нового нужна новая встреча.')
    shutil.copytree(settings().avatar_player_assets, directory)
    (directory / 'index.html').rename(directory / 'avatar')
    write_session(directory, {'status': 'waiting', 'created_at': time.time()})
    return url


def find_join(db, pid, sid):
    joins = db.scalars(select(Action).where(Action.profile_id == pid, Action.tool == 'join_meeting', Action.status == 'completed')).all()
    join = next((a for a in joins if a.payload.get('session_id') == sid and a.payload.get('live_avatar')), None)
    if not join:
        raise NotConfigured('Сначала подключите эту встречу с включённым LiveAvatar sandbox')
    return join


def audio_file(pid, sha):
    if not re.fullmatch(r'[a-f0-9]{64}', sha):
        raise NotConfigured('Некорректный хэш аудио')
    owner = hashlib.sha256(pid.encode()).hexdigest()
    return Path(settings().avatar_audio_root) / owner / (sha + '.pcm')


def synthesize(pid, text):
    configured()
    try:
        result = subprocess.run([sys.executable, '-m', 'app.avatar_tts', settings().avatar_piper_model],
                                input=text.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=45, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        raise NotConfigured('Локальный синтез не завершён. Проверьте Piper или сократите реплику до 30 секунд.') from exc
    pcm = result.stdout
    if not pcm or len(pcm) % 2 or len(pcm) > 30 * 48000:
        raise NotConfigured('Аудио должно быть PCM16, 24 кГц, моно, до 30 секунд')
    sha = hashlib.sha256(pcm).hexdigest()
    path = audio_file(pid, sha)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(pcm)
    path.chmod(0o600)
    return sha, len(pcm) / 48000


def call(cfg, path, body, bearer=None):
    headers = {'Authorization': 'Bearer ' + bearer} if bearer else {'X-API-KEY': cfg['api_key']}
    try:
        response = httpx.post(API + path, headers=headers, json=body, timeout=15)
        response.raise_for_status()
        return response.json()['data']
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code < 500:
            raise NotConfigured('LiveAvatar HTTP ' + str(exc.response.status_code)) from exc
        raise DeliveryUnknown('Результат LiveAvatar неизвестен; повтор запрещён') from exc
    except (httpx.TransportError, ValueError, KeyError) as exc:
        raise DeliveryUnknown('Ответ LiveAvatar не подтверждён; повтор запрещён') from exc


def validate_stream_url(url):
    uri = urlparse(url)
    # Hosted LITE API returns this HeyGen signaling host, outside liveavatar.com.
    host = uri.hostname or ''
    if (uri.scheme != 'wss' or uri.username or uri.password or uri.port not in (None,443)
            or not (host.endswith('.liveavatar.com') or host == 'webrtc-signaling.heygen.io')):
        raise DeliveryUnknown('Неожиданный адрес речевого канала LiveAvatar')


def speak_stream(stream, pcm, event_id):
    from websockets.sync.client import connect
    validate_stream_url(stream['ws_url'])
    deadline = time.monotonic() + 50
    submitted = False
    with connect(stream['ws_url'], open_timeout=10, close_timeout=2, max_size=1024*1024) as ws:
        while time.monotonic() < deadline:
            event = json.loads(ws.recv(timeout=max(.1, deadline - time.monotonic())))
            if event.get('type') == 'session.state_updated' and event.get('state') == 'connected' and not submitted:
                # Let the remote page attach both video and audio before the first words.
                time.sleep(3)
                for offset in range(0, len(pcm), 48000):
                    ws.send(json.dumps({'type': 'agent.speak', 'event_id': event_id,
                                        'audio': base64.b64encode(pcm[offset:offset+48000]).decode()}))
                ws.send(json.dumps({'type': 'agent.speak_end'}))
                submitted = True
            if submitted and event.get('type') == 'agent.speak_ended' and event.get('source_event_id') == event_id:
                return
            if event.get('type') in ('error', 'agent.speak_interrupted'):
                raise DeliveryUnknown('Речь прервана или отклонена; проверьте запись встречи')
    raise DeliveryUnknown('LiveAvatar не подтвердил завершение речи; повтор запрещён')


def dispatch(db, action):
    from .services import scoped
    from .meetings_attendee import request
    p = action.payload
    session = scoped(db, MeetingSession, action.profile_id, p['session_id'])
    join = find_join(db, action.profile_id, session.id)
    cfg = config_for(db, action.profile_id, 'avatar')
    meeting_cfg = config_for(db, action.profile_id, 'meetings')
    if not cfg.get('api_key') or cfg.get('sandbox') is not True or p.get('sandbox') is not True or p.get('avatar_id') != AVATAR:
        raise NotConfigured('Разрешён только бесплатный LiveAvatar sandbox Wayne')
    if meeting_cfg.get('provider') != 'attendee' or p.get('join_id') != join.id or p.get('bot_id') != session.bot_id:
        raise NotConfigured('Подключение встречи изменилось после подготовки реплики')
    directory, _ = player_location(join)
    if not directory.exists():
        raise NotConfigured('Плеер этой встречи не найден')
    state = json.loads((directory / 'session.json').read_text())
    if state.get('status') != 'waiting' or time.time() - state.get('created_at', 0) > 9*60:
        raise NotConfigured('Время запуска плеера истекло. Нужен новый вход в Zoom.')
    pcm = audio_file(action.profile_id, p['audio_sha256']).read_bytes()
    if hashlib.sha256(pcm).hexdigest() != p['audio_sha256'] or not 0 < len(pcm) <= 30*48000:
        raise NotConfigured('Утверждённое аудио изменилось или превышает лимит')
    if request(meeting_cfg, 'GET', '/bots/' + session.bot_id).get('state') != 'joined_recording':
        raise NotConfigured('Бот ещё не записывает встречу. Допустите его в Zoom и разрешите запись.')
    # Cross-process lock persists even if the process dies after a provider write.
    try:
        with (directory / 'started').open('x') as lock:
            lock.write(action.id)
    except FileExistsError as exc:
        raise DeliveryUnknown('Эта sandbox-сессия уже запускалась. Повторная речь запрещена.') from exc
    avatar_id = None
    phase = 'token'
    try:
        token = call(cfg, '/v1/sessions/token', {'mode': 'LITE', 'is_sandbox': True, 'avatar_id': AVATAR})
        avatar_id = token.get('session_id')
        phase = 'start'
        stream = call(cfg, '/v1/sessions/start', None, token['session_token'])
        avatar_id = stream.get('session_id', avatar_id)
        if not avatar_id or stream.get('max_session_duration') != 60:
            raise DeliveryUnknown('Провайдер не подтвердил sandbox на 60 секунд')
        phase = 'speech'
        write_session(directory, {'livekit_url': stream['livekit_url'], 'livekit_client_token': stream['livekit_client_token'],
                                  'expires_at': int(time.time()*1000) + 60000})
        speak_stream(stream, pcm, action.id)
    except Exception as exc:
        # Once token creation was attempted, uncertainty never becomes a retryable error.
        raise DeliveryUnknown(f'LiveAvatar: этап {phase}, {type(exc).__name__}. Запуск или речь не подтверждены. Проверьте Zoom и кабинет LiveAvatar; повтор запрещён.') from exc
    finally:
        write_session(directory, {'status': 'ended'})
        if avatar_id:
            try:
                call(cfg, '/v1/sessions/stop', {'session_id': avatar_id, 'reason': 'USER_CLOSED'})
            except Exception as exc:
                raise DeliveryUnknown('Остановка LiveAvatar не подтверждена; проверьте кабинет. Повтор речи запрещён.') from exc
    db.add(Usage(profile_id=action.profile_id, model='liveavatar-sandbox', purpose='avatar', duration_ms=round(len(pcm)/48), cost=0))
    return {'sandbox': True, 'speech': 'ended', 'seconds': len(pcm)/48000,
            'message': 'LiveAvatar подтвердил завершение речи. Получение звука в Zoom проверяется по записи или субтитрам.'}
