import io, json, os, secrets, socket, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
Q = json.loads((ROOT / 'questions.json').read_text(encoding='utf-8'))
KEY = os.environ.get('ADMIN_KEY') or secrets.token_urlsafe(18)
PORT = int(os.environ.get('PORT', '8000'))
PLAYER = f'http://localhost:{PORT}/?role=player'
LOCK = threading.RLock()
DEV = {}
HISTORY = []


class ActionError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def fresh():
    return dict(
        scores=[0] * 9,
        used=[],
        active=None,
        phase='lobby',
        winner=None,
        excluded=[],
        wrongChoices=[],
        deadline=0,
        rev=0,
        event='',
        round=0,
        feedback=None,
        locked=False,
    )


S = fresh()


def event(e):
    S['rev'] += 1
    S['event'] = e


def is_valid_key(candidate):
    return isinstance(candidate, str) and bool(candidate) and secrets.compare_digest(candidate, KEY)


def snapshot(admin=False):
    now = time.time()
    s = dict(S)
    s['isAdmin'] = bool(admin)
    s['counts'] = [sum(1 for g, t, n in DEV.values() if g == i and now - t < 15) for i in range(9)]
    s['members'] = (
        [[{'id': k, 'name': n} for k, (g, t, n) in DEV.items() if g == i and now - t < 15] for i in range(9)]
        if admin
        else []
    )
    s['now'] = now
    s['canUndo'] = len(HISTORY) > 0
    s['totalQuestions'] = len(Q)
    if S['active'] is not None:
        s['question'] = dict(Q[S['active']])
        if S['phase'] != 'reveal':
            s['question'].pop('answer', None)
    return s


def action(d, admin):
    global S
    if not isinstance(d, dict):
        raise ActionError('Dữ liệu gửi lên không hợp lệ', 400)
    a = d.get('action')
    now = time.time()

    if a == 'join':
        try:
            g = int(d['team'])
        except (KeyError, TypeError, ValueError):
            raise ActionError('Vui lòng chọn nhóm hợp lệ', 400)
        if not (0 <= g < 9):
            raise ActionError('Nhóm không hợp lệ', 400)
        dev_id = str(d.get('id', '')).strip()
        if not dev_id:
            raise ActionError('Thiếu mã thiết bị', 400)
        if S['locked'] and dev_id not in DEV:
            raise ActionError('Phòng đã khóa tham gia', 403)
        name = str(d.get('name', '')).strip()[:80] or 'Thành viên'
        DEV[dev_id] = (g, now, name)
        return

    if a == 'buzz':
        dev_id = d.get('id')
        g = DEV.get(dev_id, (-1, 0, ''))[0]
        if g < 0:
            raise ActionError('Bạn chưa tham gia nhóm nào', 400)
        if S['phase'] != 'open':
            msg = 'Nhóm khác đã bấm chuông trước' if S['phase'] == 'answer' else 'Hiện chưa mở chuông'
            raise ActionError(msg, 409)
        if g in S['excluded']:
            raise ActionError('Nhóm của bạn đã hết lượt ở câu này', 403)
        if d.get('round') is not None and d.get('round') != S['round']:
            raise ActionError('Trạng thái đã thay đổi, vui lòng bấm lại', 409)
        S.update(phase='answer', winner=g, deadline=0)
        event('bell')
        return

    if not admin:
        raise ActionError('Sai mã quản trị', 403)

    if a == 'start':
        if S['phase'] != 'lobby':
            raise ActionError('Trò chơi đã bắt đầu', 409)
        S.update(phase='board')
        event('start')
    elif a == 'lock':
        S['locked'] = not S['locked']
        event('lock')
    elif a == 'remove':
        DEV.pop(d.get('member'), None)
        event('remove')
    elif a == 'select':
        if S['phase'] != 'board':
            raise ActionError('Chỉ có thể chọn ô khi đang ở bảng câu hỏi', 409)
        try:
            n = int(d['n'])
        except (KeyError, TypeError, ValueError):
            raise ActionError('Ô câu hỏi không hợp lệ', 400)
        if not (0 <= n < len(Q)) or n in S['used']:
            raise ActionError('Ô câu hỏi không hợp lệ hoặc đã được chọn', 400)
        HISTORY.clear()
        S.update(
            active=n,
            phase='open',
            winner=None,
            excluded=[],
            wrongChoices=[],
            feedback=None,
            deadline=0,
            round=S['round'] + 1,
        )
        event('open')
    elif a == 'pick_team':
        if S['active'] is None or S['phase'] not in ('open', 'answer'):
            raise ActionError('Chỉ có thể chọn nhóm khi đang mở câu hỏi', 409)
        try:
            g = int(d['team'])
        except (KeyError, TypeError, ValueError):
            raise ActionError('Nhóm không hợp lệ', 400)
        if not (0 <= g < 9):
            raise ActionError('Nhóm không hợp lệ', 400)
        if g in S['excluded']:
            raise ActionError('Nhóm này đã hết lượt ở câu hiện tại', 403)
        S.update(phase='answer', winner=g, deadline=0)
        event('bell')
    elif a == 'choose':
        if S['active'] is None or S['phase'] not in ('open', 'answer'):
            raise ActionError('Không thể chọn đáp án ở trạng thái này', 409)
        if d.get('round') is not None and d.get('round') != S['round']:
            raise ActionError('Trạng thái đã thay đổi, vui lòng thử lại', 409)
        q = Q[S['active']]
        opts = q['options']
        try:
            chosen = int(d['choice'])
        except (KeyError, TypeError, ValueError):
            raise ActionError('Lựa chọn không hợp lệ', 400)
        if not (0 <= chosen < len(opts)):
            raise ActionError('Lựa chọn không hợp lệ', 400)
        if chosen in S['wrongChoices']:
            raise ActionError('Đáp án này đã được chọn sai trước đó', 409)
        is_correct = q['answer'].startswith(opts[chosen])
        HISTORY.append(json.loads(json.dumps(S)))
        g = S['winner'] if S['phase'] == 'answer' else None
        if g is not None:
            S['scores'][g] += 10 if is_correct else -20
        S['feedback'] = {'team': g, 'correct': is_correct, 'choice': chosen}
        if is_correct:
            S.update(phase='reveal', deadline=0)
            event('correct')
        else:
            S['wrongChoices'].append(chosen)
            if g is not None:
                S['excluded'].append(g)
            S.update(
                phase='open' if len(S['excluded']) < 9 else 'reveal',
                winner=None,
                deadline=0,
                round=S['round'] + 1,
            )
            event('wrong')
    elif a in ('correct', 'wrong'):
        if S['phase'] != 'answer':
            raise ActionError('Chưa có nhóm nào giành quyền trả lời', 409)
        if d.get('round') is not None and d.get('round') != S['round']:
            raise ActionError('Trạng thái đã thay đổi, vui lòng thử lại', 409)
        q = Q[S['active']]
        if q['options']:
            raise ActionError('Câu hỏi này cần chọn đáp án trực tiếp', 400)
        HISTORY.append(json.loads(json.dumps(S)))
        g = S['winner']
        is_correct = a == 'correct'
        S['scores'][g] += 10 if is_correct else -20
        S['feedback'] = {'team': g, 'correct': is_correct, 'choice': None}
        if is_correct:
            S.update(phase='reveal', deadline=0)
            event('correct')
        else:
            S['excluded'].append(g)
            S.update(
                phase='open' if len(S['excluded']) < 9 else 'reveal',
                winner=None,
                deadline=0,
                round=S['round'] + 1,
            )
            event('wrong')
    elif a == 'reveal':
        if S['active'] is None:
            raise ActionError('Chưa chọn câu hỏi', 409)
        S.update(phase='reveal', deadline=0)
        event('reveal')
    elif a == 'next':
        if S['active'] is None:
            raise ActionError('Chưa chọn câu hỏi', 409)
        S['used'].append(S['active'])
        S.update(
            active=None,
            phase='finished' if len(S['used']) == len(Q) else 'board',
            winner=None,
            excluded=[],
            wrongChoices=[],
            feedback=None,
            deadline=0,
        )
        HISTORY.clear()
        event('finish' if S['phase'] == 'finished' else 'next')
    elif a == 'undo':
        if not HISTORY:
            raise ActionError('Không có thao tác để hoàn tác', 409)
        r = S['rev']
        S = HISTORY.pop()
        S['rev'] = r
        S['deadline'] = 0
        event('undo')
    elif a == 'reset':
        r = S['rev']
        rd = S['round']
        S = fresh()
        S.update(rev=r, round=rd + 1)
        HISTORY.clear()
        event('reset')
    else:
        raise ActionError('Thao tác không hợp lệ', 400)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, kind='application/json; charset=utf-8', status=200):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        p = parse_qs(u.query)
        admin = is_valid_key(p.get('key', [''])[0])
        if u.path == '/state':
            with LOCK:
                dev_id = p.get('id', [''])[0]
                if dev_id in DEV:
                    DEV[dev_id] = (DEV[dev_id][0], time.time(), DEV[dev_id][2])
                s = snapshot(admin)
            self.send(s)
        elif u.path == '/qr':
            try:
                import qrcode
                import qrcode.image.svg

                host = self.headers.get('Host')
                proto = 'https' if (self.headers.get('X-Forwarded-Proto') == 'https' or os.environ.get('RENDER')) else 'http'
                if os.environ.get('RENDER_EXTERNAL_URL'):
                    qr_url = f"{os.environ['RENDER_EXTERNAL_URL'].rstrip('/')}/?role=player"
                elif os.environ.get('RENDER') and host:
                    qr_url = f'{proto}://{host}/?role=player'
                else:
                    qr_url = PLAYER
                b = io.BytesIO()
                qrcode.make(qr_url, image_factory=qrcode.image.svg.SvgPathImage).save(b)
                self.send(b.getvalue(), 'image/svg+xml')
            except Exception:
                self.send(b'QR unavailable', 'text/plain; charset=utf-8', 404)
        elif u.path == '/':
            self.send((ROOT / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        elif u.path == '/favicon.ico':
            self.send(b'', 'image/x-icon', 204)
        else:
            self.send({'error': 'Không tìm thấy đường dẫn'}, status=404)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path != '/action':
            self.send({'error': 'Không tìm thấy đường dẫn'}, status=404)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            raw = self.rfile.read(length) if length > 0 else b'{}'
            d = json.loads(raw.decode('utf-8'))
            admin = is_valid_key(d.get('key', '') if isinstance(d, dict) else '')
            with LOCK:
                action(d, admin)
                s = snapshot(admin)
            self.send(s)
        except ActionError as e:
            self.send({'error': str(e)}, status=e.status)
        except Exception:
            self.send({'error': 'Yêu cầu không hợp lệ'}, status=400)


if __name__ == '__main__':
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(('8.8.8.8', 80))
        ip = sock.getsockname()[0]
    except OSError:
        ip = socket.gethostbyname(socket.gethostname())
    finally:
        sock.close()
    PORT = int(os.environ.get('PORT', '8000'))
    ext_url = os.environ.get('RENDER_EXTERNAL_URL', '').rstrip('/')
    if ext_url:
        PLAYER = f'{ext_url}/?role=player'
        HOST = f'{ext_url}/?role=admin&key={KEY}'
    else:
        PLAYER = f'http://{ip}:{PORT}/?role=player'
        HOST = f'http://localhost:{PORT}/?role=admin&key={KEY}&lan={ip}'
    server = ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
    print('TRANG NGUOI CHOI:', PLAYER, '\nTRANG DIEU KHIEN:', HOST, flush=True)
    if not os.environ.get('NO_BROWSER') and not os.environ.get('RENDER'):
        webbrowser.open(HOST)
    server.serve_forever()
