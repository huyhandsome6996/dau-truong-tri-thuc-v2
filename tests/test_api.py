import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / 'dau-truong-v2'
PORT = 18080
HOST = socket.gethostbyname('localhost')
BASE = f'http://{HOST}:{PORT}'
ADMIN_KEY = 'testkey'


def req(path, method='GET', body=None):
    data = json.dumps(body).encode('utf-8') if body is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            raw = resp.read()
            ctype = resp.headers.get('Content-Type', '')
            payload = json.loads(raw.decode('utf-8')) if 'application/json' in ctype and raw else raw
            return resp.status, ctype, payload
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
            ctype = e.headers.get('Content-Type', '')
            payload = json.loads(raw.decode('utf-8')) if 'application/json' in ctype and raw else raw
            return e.code, ctype, payload
        finally:
            e.close()


class TestDauTruongAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = os.environ.copy()
        env['NO_BROWSER'] = '1'
        env['ADMIN_KEY'] = ADMIN_KEY
        env['PORT'] = str(PORT)
        cls.proc = subprocess.Popen(
            [sys.executable, 'server.py'],
            cwd=str(APP_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for _ in range(40):
            try:
                status, _, _ = req('/state')
                if status == 200:
                    return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError('Server failed to start')

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def setUp(self):
        status, _, _ = req('/action', 'POST', {'action': 'reset', 'key': ADMIN_KEY})
        self.assertEqual(status, 200)

    def test_static_and_paths(self):
        st, ct, body = req('/')
        self.assertEqual(st, 200)
        self.assertIn('text/html', ct)
        self.assertIn(b'icon', body)

        st, ct, body = req('/qr')
        self.assertEqual(st, 200)
        self.assertIn('image/svg+xml', ct)
        self.assertIn(b'<svg', body)

        st, _, _ = req('/favicon.ico')
        self.assertEqual(st, 204)

        st, _, data = req('/not-action', 'POST', {'action': 'start', 'key': ADMIN_KEY})
        self.assertEqual(st, 404)
        self.assertIn('error', data)

    def test_admin_auth_flags_and_errors(self):
        st, _, s = req('/state')
        self.assertEqual(st, 200)
        self.assertFalse(s['isAdmin'])
        self.assertEqual(s['members'], [])

        st, _, s = req('/state?key=wrongkey')
        self.assertEqual(st, 200)
        self.assertFalse(s['isAdmin'])

        st, _, s = req(f'/state?key={ADMIN_KEY}')
        self.assertEqual(st, 200)
        self.assertTrue(s['isAdmin'])

        st, _, err = req('/action', 'POST', {'action': 'start', 'key': ''})
        self.assertEqual(st, 403)
        self.assertEqual(err['error'], 'Sai mã quản trị')

        st, _, err = req('/action', 'POST', {'action': 'start', 'key': 'bad'})
        self.assertEqual(st, 403)
        self.assertEqual(err['error'], 'Sai mã quản trị')

    def test_join_lock_rename_remove(self):
        st, _, s = req('/action', 'POST', {'action': 'join', 'id': 'p1', 'team': 0, 'name': 'An'})
        self.assertEqual(st, 200)
        st, _, s = req('/action', 'POST', {'action': 'join', 'id': 'p2', 'team': 0, 'name': 'Binh'})
        self.assertEqual(st, 200)
        self.assertEqual(s['counts'][0], 2)

        st, _, s = req('/action', 'POST', {'action': 'join', 'id': 'p2', 'team': 1, 'name': 'Binh Moi'})
        self.assertEqual(st, 200)
        self.assertEqual(s['counts'][0], 1)
        self.assertEqual(s['counts'][1], 1)

        st, _, s = req('/action', 'POST', {'action': 'lock', 'key': ADMIN_KEY})
        self.assertTrue(s['locked'])

        st, _, err = req('/action', 'POST', {'action': 'join', 'id': 'p3', 'team': 2, 'name': 'Chi'})
        self.assertEqual(st, 403)
        self.assertIn('khóa', err['error'].lower())

        st, _, s = req('/action', 'POST', {'action': 'remove', 'member': 'p2', 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['counts'][1], 0)

        req('/action', 'POST', {'action': 'lock', 'key': ADMIN_KEY})
        st, _, s = req('/action', 'POST', {'action': 'join', 'id': 'p3', 'team': 2, 'name': 'Chi'})
        self.assertEqual(st, 200)
        self.assertEqual(s['counts'][2], 1)

    def test_buzz_stale_round_and_multi_undo(self):
        req('/action', 'POST', {'action': 'join', 'id': 'p1', 'team': 0, 'name': 'An'})
        req('/action', 'POST', {'action': 'join', 'id': 'p2', 'team': 1, 'name': 'Binh'})
        req('/action', 'POST', {'action': 'start', 'key': ADMIN_KEY})
        st, _, s = req('/action', 'POST', {'action': 'select', 'n': 0, 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        rd = s['round']

        st, _, err = req('/action', 'POST', {'action': 'buzz', 'id': 'p1', 'round': rd - 1})
        self.assertEqual(st, 409)
        self.assertIn('error', err)

        st, _, s = req('/action', 'POST', {'action': 'buzz', 'id': 'p1', 'round': rd})
        self.assertEqual(st, 200)
        self.assertEqual(s['winner'], 0)
        st, _, s = req('/action', 'POST', {'action': 'choose', 'choice': 0, 'round': s['round'], 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['scores'][0], -20)
        self.assertEqual(s['phase'], 'open')

        # Team 2 buzzes and answers wrong (choice 2 is C, since choice 0 is already marked wrong)
        st, _, s = req('/action', 'POST', {'action': 'buzz', 'id': 'p2', 'round': s['round']})
        self.assertEqual(st, 200)
        st, _, err = req('/action', 'POST', {'action': 'choose', 'choice': 0, 'round': s['round'], 'key': ADMIN_KEY})
        self.assertEqual(st, 409)
        st, _, s = req('/action', 'POST', {'action': 'choose', 'choice': 2, 'round': s['round'], 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['scores'][1], -20)
        self.assertEqual(s['wrongChoices'], [0, 2])
        self.assertTrue(s['canUndo'])

        st, _, s = req('/action', 'POST', {'action': 'undo', 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['scores'][1], 0)
        self.assertEqual(s['scores'][0], -20)
        self.assertTrue(s['canUndo'])

        st, _, s = req('/action', 'POST', {'action': 'undo', 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['scores'][0], 0)
        self.assertFalse(s['canUndo'])

        st, _, s = req('/action', 'POST', {'action': 'choose', 'choice': 1, 'round': s['round'], 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['scores'][0], 10)
        self.assertEqual(s['phase'], 'reveal')

        st, _, ps = req('/state?id=p1')
        self.assertFalse(ps['isAdmin'])
        self.assertIn('answer', ps['question'])

    def test_full_20_questions_and_no_option_question(self):
        req('/action', 'POST', {'action': 'join', 'id': 'p1', 'team': 0, 'name': 'An'})
        req('/action', 'POST', {'action': 'start', 'key': ADMIN_KEY})
        questions = json.loads((APP_DIR / 'questions.json').read_text(encoding='utf-8'))

        for idx, q in enumerate(questions):
            st, _, s = req('/action', 'POST', {'action': 'select', 'n': idx, 'key': ADMIN_KEY})
            self.assertEqual(st, 200)
            self.assertNotIn('answer', s['question'])

            st, _, s = req('/action', 'POST', {'action': 'buzz', 'id': 'p1', 'round': s['round']})
            self.assertEqual(st, 200)

            if q['options']:
                correct_idx = next(i for i, opt in enumerate(q['options']) if q['answer'].startswith(opt))
                st, _, s = req('/action', 'POST', {'action': 'choose', 'choice': correct_idx, 'round': s['round'], 'key': ADMIN_KEY})
            else:
                st, _, s = req('/action', 'POST', {'action': 'correct', 'round': s['round'], 'key': ADMIN_KEY})
            self.assertEqual(st, 200)
            self.assertEqual(s['phase'], 'reveal')

            st, _, s = req('/action', 'POST', {'action': 'next', 'key': ADMIN_KEY})
            self.assertEqual(st, 200)

        self.assertEqual(s['phase'], 'finished')
        self.assertEqual(s['scores'][0], 200)

    def test_direct_choose_and_pick_team(self):
        req('/action', 'POST', {'action': 'join', 'id': 'p2', 'team': 1, 'name': 'Binh'})
        req('/action', 'POST', {'action': 'start', 'key': ADMIN_KEY})
        st, _, s = req('/action', 'POST', {'action': 'select', 'n': 0, 'key': ADMIN_KEY})
        self.assertEqual(st, 200)

        # Admin clicks wrong option A directly in open phase -> marked wrong, bell stays open, scores unchanged
        st, _, s = req('/action', 'POST', {'action': 'choose', 'choice': 0, 'round': s['round'], 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['phase'], 'open')
        self.assertEqual(s['wrongChoices'], [0])
        self.assertEqual(s['scores'][0], 0)

        # Admin picks Team 1 directly, answers wrong -> -20, Team 1 excluded, bell reopens for Team 2
        st, _, s = req('/action', 'POST', {'action': 'pick_team', 'team': 0, 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['winner'], 0)
        st, _, s = req('/action', 'POST', {'action': 'choose', 'choice': 2, 'round': s['round'], 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['scores'][0], -20)
        self.assertEqual(s['excluded'], [0])
        self.assertEqual(s['wrongChoices'], [0, 2])
        self.assertEqual(s['phase'], 'open')

        # Team 2 buzzes and chooses correct option B -> +10 and auto-reveals
        st, _, s = req('/action', 'POST', {'action': 'buzz', 'id': 'p2', 'round': s['round']})
        self.assertEqual(st, 200)
        st, _, s = req('/action', 'POST', {'action': 'choose', 'choice': 1, 'round': s['round'], 'key': ADMIN_KEY})
        self.assertEqual(st, 200)
        self.assertEqual(s['scores'][1], 10)
        self.assertEqual(s['phase'], 'reveal')


if __name__ == '__main__':
    unittest.main(verbosity=2)
