# -*- coding: utf-8 -*-
"""
Denius — Trợ Lý Xinh Đẹp
- Bắt buộc tham gia @deniusthongbao
- Dùng 100% thuật toán HŨ từ file HTML (ensemble + meta-learning)
- Lưu học vĩnh viễn
- AI giám sát ổn định, tạm dừng khi bất ổn
- Gấp thếp chuẩn, không all-in
"""
import telebot, requests, json, time, threading, hashlib, base64, os, logging, socketio, sys, atexit
from datetime import datetime, timedelta
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from logging.handlers import RotatingFileHandler

# ═══════════════ CHỐNG CHẠY TRÙNG ═══════════════
PID_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sbot.pid")
if os.path.exists(PID_FILE):
    try:
        with open(PID_FILE) as f: old = int(f.read().strip())
        os.kill(old, 0); print("❌ Bot đang chạy."); sys.exit(1)
    except (OSError, ValueError): pass
with open(PID_FILE, "w") as f: f.write(str(os.getpid()))
atexit.register(lambda: os.remove(PID_FILE) if os.path.exists(PID_FILE) else None)

# ═══════════════ CONFIG ═══════════════
BOT_TOKEN = "8952086579:AAEVBnz0qehsis7EHTe-kgWY4EzJZXl5dL8"
ADMIN_ID = 7749647263
ADMIN_USERNAME = "@Denius09"
REQUIRED_GROUP = "@deniusthongbao"
GROUP_LINK = "https://t.me/deniusthongbao"

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(DATA_DIR, "sbot.log")

LOGIN_API = "https://apifo88daigia.tele68.com/api?c=3&un={u}&pw={p}&cp=R&cl=R&pf=web&at="
LOBBY_API = "https://wlb.tele68.com/v1/lobby/auth/login?cp=R&cl=R&pf=web&at="
HU_HIST_API = "https://wtx.tele68.com/v1/tx/sessions"
HU_HOST = "https://wtx.tele68.com"; HU_PATH = "tx"; HU_NS = "/tx"

MIN_BET = 1000
API_TIMEOUT = 8
PAYOUT_RATE = 0.98

try:
    import websocket; WS_T = ["websocket", "polling"]
except: WS_T = ["polling"]

# Logger
logger = logging.getLogger("QB")
logger.setLevel(logging.INFO)
fh = RotatingFileHandler(LOG_FILE, maxBytes=5*1024*1024, backupCount=2, encoding="utf-8")
fh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
if not logger.handlers:
    logger.addHandler(fh); logger.addHandler(logging.StreamHandler(sys.stdout))
for n in ["engineio", "socketio", "urllib3", "telebot"]:
    logging.getLogger(n).setLevel(logging.WARNING)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

user_states = {}
active_sockets = {}
bet_lock = threading.Lock()
predictors = {}  # global per game

# ═══════════════ UTIL ═══════════════
def md5_h(t): return hashlib.md5(t.encode()).hexdigest()

def _fmoney(data):
    if isinstance(data, dict):
        for k in ["money", "balance", "coin", "xu", "vnd", "amount", "wallet", "cash"]:
            if k in data and isinstance(data[k], (int, float, str)):
                try: return float(str(data[k]).replace(",", "").replace(".", ""))
                except: pass
        for v in data.values():
            r = _fmoney(v)
            if r is not None: return r
    elif isinstance(data, list):
        for v in data:
            r = _fmoney(v)
            if r is not None: return r
    return None

def lc_login(u, pw):
    try:
        r = requests.get(LOGIN_API.format(u=u, p=md5_h(pw)), timeout=12).json()
        if not r.get("success"): return {"_error": "Tài khoản hoặc mật khẩu không đúng"}
        if r.get("token") and not r.get("accessToken"):
            return {"token": r["token"], "nickname": "Người dùng", "money": r.get("money", 0)}
        sk = r["sessionKey"] + "=" * ((4 - len(r["sessionKey"]) % 4) % 4)
        nn = json.loads(base64.b64decode(sk)).get("nickname")
        r2 = requests.post(LOBBY_API, json={"nickName": nn, "accessToken": r["accessToken"]}, timeout=12).json()
        if not r2.get("token"): return {"_error": "Xác thực thất bại"}
        m = _fmoney(r2) or _fmoney(r) or 0
        return {"token": r2["token"], "nickname": nn, "money": int(m)}
    except Exception as e:
        return {"_error": "Lỗi hệ thống, thử lại sau"}

def safe_delete(msg):
    try: bot.delete_message(msg.chat.id, msg.message_id)
    except: pass

def send(uid, text, kb=None):
    try: bot.send_message(uid, text, reply_markup=kb)
    except Exception as e: logger.warning(f"Send fail {uid}: {e}")

# ═══════════════ THUẬT TOÁN (PORT 100% TỪ HTML) ═══════════════
def to_tx(r):
    if r in ('TAI', 'T', 1, '1'): return 'T'
    if r in ('XIU', 'X', 0, '0'): return 'X'
    return None

def to_txiu(v): return 'TAI' if v == 'T' else 'XIU'
def flip(v): return 'X' if v == 'T' else 'T'

def build_runs(results):
    if not results: return []
    runs = []; cur, cnt = results[0], 1
    for r in results[1:]:
        if r == cur: cnt += 1
        else: runs.append({'val': cur, 'len': cnt}); cur, cnt = r, 1
    runs.append({'val': cur, 'len': cnt}); return runs

def current_run(results):
    if not results: return {'val': None, 'len': 0}
    val = results[-1]; ln = 1
    for i in range(len(results)-2, -1, -1):
        if results[i] == val: ln += 1
        else: break
    return {'val': val, 'len': ln}

def cau_bet(res):
    cr = current_run(res)
    if not cr['val'] or cr['len'] < 2: return None, 0
    if 2 <= cr['len'] <= 4: return cr['val'], 55 + cr['len']*3
    return None, 0

def cau_bet_dai_be(res):
    cr = current_run(res)
    if not cr['val']: return None, 0
    if cr['len'] >= 8: return flip(cr['val']), 78
    if cr['len'] >= 6: return flip(cr['val']), 70
    if cr['len'] >= 5: return flip(cr['val']), 63
    return None, 0

def cau_11(res):
    w = res[-8:]
    if len(w) < 4: return None, 0
    if all(w[i] != w[i-1] for i in range(1, len(w))): return flip(w[-1]), 76
    return None, 0

def cau_22(res):
    runs = build_runs(res)
    if len(runs) < 4: return None, 0
    l4 = runs[-4:]
    if not all(l4[i]['val'] != l4[i-1]['val'] for i in range(1, 4)): return None, 0
    if all(r['len'] == 2 for r in l4): return flip(runs[-1]['val']), 70
    return None, 0

def cau_33(res):
    runs = build_runs(res)
    if len(runs) < 4: return None, 0
    l4 = runs[-4:]
    if not all(l4[i]['val'] != l4[i-1]['val'] for i in range(1, 4)): return None, 0
    if all(r['len'] == 3 for r in l4): return flip(runs[-1]['val']), 67
    return None, 0

def _cau_pat(res, pat_a, pat_b, conf, exp_rule):
    runs = build_runs(res)
    if len(runs) < 5: return None, 0
    l5 = runs[-5:]; lens = [r['len'] for r in l5]
    if not all(l5[i]['val'] != l5[i-1]['val'] for i in range(1, 5)): return None, 0
    if lens == pat_a or lens == pat_b:
        lr = runs[-1]
        exp_len = exp_rule(lens[-2])
        return (flip(lr['val']) if lr['len'] >= exp_len else lr['val']), conf
    return None, 0

def cau_12(res):
    return _cau_pat(res, [1,2,1,2,1], [2,1,2,1,2], 65, lambda l: 2 if l == 1 else 1)
def cau_21(res):
    return _cau_pat(res, [2,1,2,1,2], [1,2,1,2,1], 65, lambda l: 1 if l == 2 else 2)
def cau_31(res):
    return _cau_pat(res, [3,1,3,1,3], [1,3,1,3,1], 64, lambda l: 1 if l == 3 else 3)
def cau_13(res):
    return _cau_pat(res, [1,3,1,3,1], [3,1,3,1,3], 63, lambda l: 3 if l == 1 else 1)
def cau_23(res):
    return _cau_pat(res, [2,3,2,3,2], [3,2,3,2,3], 63, lambda l: 3 if l == 2 else 2)

def cau_dao_chieu(res):
    runs = build_runs(res)
    if len(runs) < 6: return None, 0
    l6 = runs[-6:]; prev3 = l6[:3]; cur3 = l6[3:]
    if sum(r['len'] for r in prev3)/3 >= 3 and sum(r['len'] for r in cur3)/3 <= 1.5:
        return flip(runs[-1]['val']), 62
    return None, 0

def markov2(res):
    if len(res) < 8: return None, 0
    m = {}
    for i in range(len(res) - 2):
        key = res[i] + res[i+1]
        m.setdefault(key, {'T': 0, 'X': 0}); m[key][res[i+2]] += 1
    n = len(res); key = res[n-2] + res[n-1]
    if key not in m: return None, 0
    e = m[key]; tot = e['T'] + e['X']
    if not tot: return None, 0
    return ('T' if e['T'] >= e['X'] else 'X'), round(100 * max(e['T'], e['X']) / tot)

def markov1(res):
    if len(res) < 5: return None, 0
    tr = {'TT':0,'TX':0,'XT':0,'XX':0}
    for i in range(len(res)-1): tr[res[i]+res[i+1]] += 1
    last = res[-1]
    t = tr['TT'] if last == 'T' else tr['XT']
    x = tr['TX'] if last == 'T' else tr['XX']
    tot = t + x
    if not tot: return None, 0
    return ('T' if t >= x else 'X'), round(100 * max(t, x) / tot)

def cau_chu_ky(res):
    if len(res) < 10: return None, 0
    n = len(res)
    for p in range(2, 11):
        if n < p*3: continue
        check = min(p*3, n-p); hits = 0
        for i in range(check):
            if res[n-1-i] == res[n-1-i-p]: hits += 1
        if hits / check >= 0.82: return res[n-p], 68 + round(p/2)
    return None, 0

def cau_mat_can_bang(res):
    w = res[-15:]
    if len(w) < 10: return None, 0
    r = w.count('T') / len(w)
    if r >= 0.73: return 'X', 68
    if r <= 0.27: return 'T', 68
    return None, 0

def cau_momentum(res):
    w = res[-10:]
    if len(w) < 5: return None, 0
    t = x = 0
    for i, r in enumerate(w):
        wt = (i+1)/len(w)
        if r == 'T': t += wt
        else: x += wt
    tot = t + x; pred = 'T' if t >= x else 'X'
    return pred, min(round(54 + 42*abs(t-x)/tot), 73)

def cau_streak_vs_avg(res):
    runs = build_runs(res)
    if len(runs) < 5: return None, 0
    lr = runs[-1]
    hist = [r for r in runs[:-1] if r['val'] == lr['val']]
    if not hist: return None, 0
    avg = sum(r['len'] for r in hist) / len(hist)
    return (flip(lr['val']), 64) if lr['len'] >= avg else (lr['val'], 57)

def cau_guong(res):
    if len(res) < 12: return None, 0
    w = res[-12:]; mirror = sum(1 for i in range(6) if w[i] != w[11-i])
    if mirror <= 1:
        mi = 11 - (len(res) % 12)
        if 0 <= mi < 12: return w[mi], 61
    return None, 0

def cau_nhip4(res):
    if len(res) < 12: return None, 0
    n = len(res); hits = sum(1 for i in range(8) if res[n-1-i] == res[n-5-i])
    if hits >= 6: return res[n-4], 66
    return None, 0

def cau_doi_nghich(res):
    w = res[-10:]
    if len(w) < 8: return None, 0
    if all(w[i] != w[i-1] for i in range(1, len(w))): return w[-1], 60
    return None, 0

def ensemble_predict(results):
    if len(results) < 3:
        cr = current_run(results); return cr['val'] or 'T', 50
    methods = [
        (1.8, *markov2(results)),
        (1.6, *markov1(results)),
        (1.5, *cau_chu_ky(results)),
        (1.4, *cau_11(results)),
        (1.4, *cau_22(results)),
        (1.3, *cau_33(results)),
        (1.3, *cau_bet_dai_be(results)),
        (1.2, *cau_12(results)),
        (1.2, *cau_21(results)),
        (1.2, *cau_31(results)),
        (1.2, *cau_13(results)),
        (1.1, *cau_23(results)),
        (1.1, *cau_streak_vs_avg(results)),
        (1.1, *cau_nhip4(results)),
        (1.0, *cau_mat_can_bang(results)),
        (1.0, *cau_momentum(results)),
        (0.9, *cau_dao_chieu(results)),
        (0.9, *cau_guong(results)),
        (0.8, *cau_bet(results)),
        (0.7, *cau_doi_nghich(results)),
    ]
    t = x = 0
    for w, pred, conf in methods:
        if not pred or conf < 50: continue
        s = conf * w
        if pred == 'T': t += s
        else: x += s
    if t == 0 and x == 0:
        cr = current_run(results); return cr['val'] or 'T', 50
    total = t + x
    return ('T' if t >= x else 'X'), max(t, x) / total * 100

# ═══════════════ PREDICTOR (LƯU VĨNH VIỄN) ═══════════════
class Predictor:
    def __init__(self, game):
        self.game = game
        self.results = []
        self.records = []
        self.recent_sids = []
        self.pending = {}
        self.load()

    def _file(self): return os.path.join(DATA_DIR, f"sbot_learn_{self.game}.json")

    def load(self):
        try:
            if os.path.exists(self._file()):
                with open(self._file()) as f: d = json.load(f)
                self.results = d.get('results', [])
                self.records = d.get('records', [])
                self.recent_sids = d.get('recent_sids', [])
                logger.info(f"[LEARN] {self.game}: {len(self.results)} results, {len(self.records)} records")
        except Exception as e: logger.error(f"Load learn: {e}")

    def save(self):
        try:
            with open(self._file(), 'w') as f:
                json.dump({'results': self.results, 'records': self.records,
                           'recent_sids': self.recent_sids}, f)
        except Exception as e: logger.error(f"Save learn: {e}")

    def seed_from_api(self):
        if self.results: return
        try:
            r = requests.get(HU_HIST_API, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200:
                lst = sorted(r.json().get("list", []), key=lambda x: x.get("id", 0))
                for it in lst:
                    tx = to_tx(it.get("resultTruyenThong"))
                    if tx: self.results.append(tx)
                self.save()
                logger.info(f"[SEED] {self.game}: {len(self.results)} results")
        except Exception as e: logger.error(f"Seed: {e}")

    def predict_for(self, sid):
        if sid in self.pending:
            p = self.pending[sid]
            return p['predicted'], p['confidence'], p['was_reversed']
        pred, conf, is_rev = self._compute()
        self.pending[sid] = {'predicted': pred, 'confidence': conf, 'was_reversed': is_rev}
        return pred, conf, is_rev

    def _compute(self):
        if len(self.results) < 3:
            cr = current_run(self.results); return cr['val'] or 'T', 50, False
        raw, conf = ensemble_predict(self.results)
        is_rev = False
        if len(self.records) >= 10:
            r10 = self.records[-10:]
            wr = sum(1 for r in r10 if r['is_correct']) / 10
            if wr < 0.45:
                raw = flip(raw); is_rev = True
        return raw, conf, is_rev

    def resolve(self, sid, actual_tx):
        if sid in self.recent_sids: return None
        self.recent_sids.append(sid)
        if len(self.recent_sids) > 300: self.recent_sids = self.recent_sids[-300:]
        self.results.append(actual_tx)
        if len(self.results) > 200: self.results = self.results[-200:]
        correct = None
        if sid in self.pending:
            p = self.pending.pop(sid)
            correct = (p['predicted'] == actual_tx)
            self.records.append({'sid': sid, 'predicted': p['predicted'], 'actual': actual_tx,
                                 'is_correct': correct, 'was_reversed': p['was_reversed'],
                                 'confidence': p['confidence']})
            if len(self.records) > 200: self.records = self.records[-200:]
        self.save()
        return correct

    def analyze_stability(self, loss_streak=0):
        if len(self.records) < 5: return True, "Khởi động"
        r10 = self.records[-10:]
        wr10 = sum(1 for r in r10 if r['is_correct']) / len(r10)
        consec = 0
        for r in reversed(self.records):
            if not r['is_correct']: consec += 1
            else: break
        trend = 0
        if len(self.records) >= 20:
            old = self.records[-20:-10]
            trend = wr10 - sum(1 for r in old if r['is_correct']) / 10
        if consec >= 5: return False, f"Thua {consec} phiên liên tiếp"
        if wr10 < 0.35: return False, f"Hiệu suất {wr10*100:.0f}% quá thấp"
        if wr10 < 0.45 and trend < -0.15: return False, "Xu hướng giảm sút"
        if loss_streak >= 3 and wr10 < 0.55:
            return False, f"Gấp thếp cấp {loss_streak} — chờ tín hiệu chắc hơn"
        return True, "Ổn định"

def get_predictor(game):
    if game not in predictors:
        predictors[game] = Predictor(game)
        predictors[game].seed_from_api()
    return predictors[game]

# ═══════════════ GROUP CHECK ═══════════════
def is_group_member(uid):
    try:
        m = bot.get_chat_member(REQUIRED_GROUP, uid)
        return m.status in ('member', 'administrator', 'creator')
    except Exception as e:
        logger.warning(f"Member check: {e}")
        return None

def join_kb():
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(InlineKeyboardButton("📢 Tham gia nhóm", url=GROUP_LINK))
    kb.add(InlineKeyboardButton("✅ Đã tham gia", callback_data="check_join"))
    return kb

def send_join_prompt(uid):
    send(uid,
        "📢 <b>Vui lòng tham gia nhóm</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👉 {REQUIRED_GROUP}\n\n"
        "<i>Sau khi tham gia, bấm xác nhận bên dưới.</i>",
        kb=join_kb())

# ═══════════════ USER STATE ═══════════════
def get_state(uid):
    if uid not in user_states: user_states[uid] = {'step': 'new'}
    return user_states[uid]

# ═══════════════ HANDLERS ═══════════════
@bot.message_handler(commands=['start', 'menu'])
def cmd_start(msg):
    uid = msg.chat.id
    st = get_state(uid)

    m = is_group_member(uid)
    if m is False: return send_join_prompt(uid)

    if st.get('running'):
        return show_status(uid)

    st['step'] = 'await_username'
    send(uid,
        "👋 <b>Chào mừng đến QB Assistant</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Vui lòng gửi <b>tên đăng nhập</b>.\n"
        "<i>Tin nhắn sẽ tự động xóa sau khi nhận.</i>")

@bot.callback_query_handler(func=lambda c: c.data == "check_join")
def cb_check_join(cq):
    uid = cq.from_user.id
    m = is_group_member(uid)
    if m is False:
        try: bot.answer_callback_query(cq.id, "❌ Chưa tham gia nhóm", show_alert=True)
        except: pass
        return
    try: bot.answer_callback_query(cq.id, "✅ Đã xác nhận")
    except: pass
    try: bot.delete_message(cq.message.chat.id, cq.message.message_id)
    except: pass
    st = get_state(uid)
    st['step'] = 'await_username'
    send(uid,
        "👋 <b>Bắt đầu</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Vui lòng gửi <b>tên đăng nhập</b>.")

@bot.message_handler(commands=['stop'])
def cmd_stop(msg):
    uid = msg.chat.id
    st = get_state(uid)
    if not st.get('running'): return send(uid, "ℹ️ Bạn chưa có phiên nào đang chạy.")
    stop_session(uid, st, "Người dùng dừng")

@bot.message_handler(commands=['status'])
def cmd_status(msg):
    show_status(msg.chat.id)

@bot.message_handler(commands=['help'])
def cmd_help(msg):
    send(msg.chat.id,
        "💡 <b>Hướng dẫn</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "/start — Bắt đầu\n"
        "/status — Xem trạng thái\n"
        "/stop — Dừng phiên\n"
        "/help — Trợ giúp")

def show_status(uid):
    st = user_states.get(uid, {})
    if not st.get('running'):
        return send(uid, "ℹ️ Không có phiên nào đang chạy.")
    balance = st.get('balance', 0)
    target = st.get('target_balance', 0)
    base = st.get('base_bet', 0)
    ls = st.get('loss_streak', 0)
    next_bet = base * (2 ** ls)
    status = "🟡 Tạm dừng (AI)" if st.get('paused') else "🟢 Đang cược"
    profit = balance - st.get('start_balance', balance)
    send(uid,
        f"📊 <b>Trạng thái</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💰 Số dư: <b>{balance:,}đ</b>\n"
        f"🎯 Mục tiêu: <b>{target:,}đ</b>\n"
        f"💵 Cược cơ bản: {base:,}đ\n"
        f"🔁 Cấp gấp thếp: {ls} (phiên tới: {next_bet:,}đ)\n"
        f"📈 P/L: <b>{profit:+,}đ</b>\n"
        f"⚙️ Trạng thái: {status}")

@bot.message_handler(func=lambda m: m.text and not m.text.startswith('/'))
def handle_text(msg):
    uid = msg.chat.id
    st = get_state(uid)
    step = st.get('step')
    text = msg.text.strip()

    m = is_group_member(uid)
    if m is False:
        safe_delete(msg); return send_join_prompt(uid)

    if step == 'await_username':
        safe_delete(msg)
        st['username'] = text
        st['step'] = 'await_password'
        send(uid, "✅ Đã nhận tên đăng nhập.\n\nVui lòng gửi <b>mật khẩu</b>.")
        return

    if step == 'await_password':
        safe_delete(msg)
        u = st.get('username'); pw = text
        if not u:
            st['step'] = 'await_username'
            return send(uid, "⚠️ Thiếu tên đăng nhập. Gửi lại:")
        send(uid, "🔄 Đang đăng nhập...")
        r = lc_login(u, pw)
        if '_error' in r:
            st['step'] = 'await_password'
            return send(uid, f"❌ {r['_error']}\n\nGửi lại mật khẩu:")
        st['token'] = r['token']; st['nickname'] = r['nickname']; st['balance'] = r['money']
        st['start_balance'] = r['money']; st['step'] = 'await_bet'
        send(uid,
            f"🎉 <b>Đăng nhập thành công</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"👤 Tài khoản: <b>{r['nickname']}</b>\n"
            f"💰 Số dư: <b>{r['money']:,}đ</b>\n\n"
            f"Nhập <b>số tiền cược</b> mỗi phiên (VD: 10000):")
        return

    if step == 'await_bet':
        try: bet = int(text.replace(',', '').replace('.', ''))
        except: return send(uid, "⚠️ Số không hợp lệ. Nhập lại:")
        if bet < MIN_BET: return send(uid, f"⚠️ Tối thiểu {MIN_BET:,}đ. Nhập lại:")
        if bet > st['balance']: return send(uid, f"⚠️ Vượt số dư ({st['balance']:,}đ). Nhập lại:")
        st['base_bet'] = bet; st['step'] = 'await_target'
        send(uid,
            f"✅ Mức cược: <b>{bet:,}đ</b>\n\n"
            f"Nhập <b>số dư mục tiêu</b> (VD: 500000):\n"
            f"<i>Bot dừng khi số dư đạt mức này.</i>")
        return

    if step == 'await_target':
        try: target = int(text.replace(',', '').replace('.', ''))
        except: return send(uid, "⚠️ Số không hợp lệ. Nhập lại:")
        if target <= st['balance']:
            return send(uid, f"⚠️ Mục tiêu phải > số dư hiện tại ({st['balance']:,}đ). Nhập lại:")
        st['target_balance'] = target
        st['running'] = True; st['step'] = 'running'
        st['loss_streak'] = 0; st['bet_for_session'] = None
        st['paused'] = False; st['bet_history'] = []
        st['total_profit'] = 0
        send(uid,
            f"🚀 <b>Bắt đầu hành trình</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💵 Cược mỗi phiên: <b>{st['base_bet']:,}đ</b>\n"
            f"🎯 Mục tiêu: <b>{target:,}đ</b>\n"
            f"📊 Số dư: <b>{st['balance']:,}đ</b>\n\n"
            f"<i>Đang kết nối bàn...</i>")
        threading.Thread(target=start_ws, args=(uid, st['token']), daemon=True).start()
        return

# ═══════════════ WEBSOCKET ═══════════════
def start_ws(uid, token):
    st = user_states.get(uid)
    if not st: return
    if uid in active_sockets:
        try: active_sockets[uid].disconnect()
        except: pass
        active_sockets.pop(uid, None)

    sio = socketio.Client(reconnection=True, reconnection_attempts=999, reconnection_delay=3)
    active_sockets[uid] = sio
    predictor = get_predictor('hu')
    ns = HU_NS

    @sio.event(namespace=ns)
    def connect():
        if st.get('running'):
            send(uid, "🟢 <b>Đã kết nối bàn chơi.</b>")

    @sio.on("new-session", namespace=ns)
    def on_new_session(data):
        if not st.get('running'): return
        sid = str(data.get("id") or data.get("sessionId") or "").strip()
        if not sid: return
        st['session_id'] = sid
        st['bet_for_session'] = None
        pred, conf, is_rev = predictor.predict_for(sid)
        logger.info(f"[NEW] sid={sid} pred={pred} conf={conf:.0f}% rev={is_rev}")

    @sio.on("tick-update", namespace=ns)
    def on_tick(data):
        if not st.get('running'): return
        if data.get("state") != "BETTING": return
        with bet_lock:
            sid = st.get('session_id')
            if not sid or st.get('bet_for_session') == sid: return
            if st.get('paused'): return
            if sid not in predictor.pending: return
            p = predictor.pending[sid]
            pred = p['predicted']

            base = st.get('base_bet', MIN_BET)
            loss_streak = st.get('loss_streak', 0)
            bet_amount = base * (2 ** loss_streak)
            balance = st.get('balance', 0)

            if balance < bet_amount:
                stop_session(uid, st, "Không đủ vốn cược phiên tiếp theo")
                return

            pred_txiu = to_txiu(pred)
            try: sio.emit("bet", {"type": pred_txiu, "amount": bet_amount}, namespace=ns)
            except Exception as e:
                logger.error(f"Bet emit: {e}"); return

            st['bet_for_session'] = sid
            st['current_bet'] = bet_amount
            st['current_pred'] = pred_txiu

        emoji = "🔵" if pred_txiu == "TAI" else "🔴"
        rev_note = " <i>(đảo)</i>" if p['was_reversed'] else ""
        send(uid,
            f"🎯 <b>Phiên #{sid}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💵 Cược: <b>{bet_amount:,}đ</b>\n"
            f"🎲 Chọn: {emoji} <b>{pred_txiu}</b>{rev_note}\n"
            f"📊 Số dư: {balance:,}đ")

    @sio.on("bet-result", namespace=ns)
    def on_bet_result(data):
        if "postBalance" in data: st['balance'] = data["postBalance"]
        if data.get("success") is False:
            logger.warning(f"Bet failed: {data}")
            st['bet_for_session'] = None

    @sio.on("session-result", namespace=ns)
    def on_result(data):
        if not st.get('running'): return
        sid = str(data.get("id") or data.get("sessionId") or "").strip()
        actual_raw = data.get("resultTruyenThong") or data.get("result") or ""
        actual_tx = to_tx(actual_raw)
        if "postBalance" in data: st['balance'] = data["postBalance"]
        if not actual_tx:
            logger.warning(f"Unknown result: {actual_raw}"); return

        predictor.resolve(sid, actual_tx)

        if st.get('bet_for_session') == sid:
            bet = st['current_bet']; pred_txiu = st['current_pred']
            actual_txiu = to_txiu(actual_tx)
            won = (pred_txiu == actual_txiu)
            if won:
                st['loss_streak'] = 0
                pnl = int(bet * PAYOUT_RATE)
                st['total_profit'] = st.get('total_profit', 0) + pnl
            else:
                st['loss_streak'] = st.get('loss_streak', 0) + 1
                st['total_profit'] = st.get('total_profit', 0) - bet
                pnl = -bet
            st['bet_history'].append({'sid': sid, 'bet': bet, 'pred': pred_txiu,
                                       'actual': actual_txiu, 'won': won, 'pnl': pnl})
            st['bet_for_session'] = None

            emo = "🔵" if actual_txiu == "TAI" else "🔴"
            if won:
                send(uid,
                    f"✅ <b>Thắng</b> — Phiên #{sid}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎲 KQ: {emo} <b>{actual_txiu}</b>\n"
                    f"💰 <b>+{pnl:,}đ</b>\n"
                    f"📊 Số dư: {st['balance']:,}đ")
            else:
                send(uid,
                    f"❌ <b>Thua</b> — Phiên #{sid}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎲 KQ: {emo} <b>{actual_txiu}</b>\n"
                    f"💰 <b>-{bet:,}đ</b>\n"
                    f"📊 Số dư: {st['balance']:,}đ")

            if st['balance'] >= st['target_balance']:
                return stop_session(uid, st, None, win=True)
            next_bet = st['base_bet'] * (2 ** st['loss_streak'])
            if st['balance'] < next_bet:
                return stop_session(uid, st, "Không đủ vốn cược phiên tiếp theo")

        stable, reason = predictor.analyze_stability(st.get('loss_streak', 0))
        if st.get('running'):
            if st.get('paused') and stable:
                st['paused'] = False
                send(uid, "🟢 <b>AI báo ổn định</b>\nTiếp tục cược.")
            elif not st.get('paused') and not stable:
                st['paused'] = True
                send(uid,
                    f"🟡 <b>AI tạm dừng</b>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"📋 {reason}\n"
                    f"<i>Chờ tín hiệu tốt hơn...</i>")

    try:
        sio.connect(HU_HOST, socketio_path=HU_PATH, namespaces=[ns],
                    transports=WS_T, auth={"token": token}, wait_timeout=20,
                    headers={"User-Agent": "Mozilla/5.0", "Origin": "https://lc79b.bet"})
        while st.get('running') and sio.connected:
            sio.sleep(1)
    except Exception as e:
        logger.error(f"WS error {uid}: {e}")
        if st.get('running'):
            send(uid, "⚠️ Mất kết nối bàn. Vui lòng /start lại.")
            st['running'] = False

def stop_session(uid, st, reason, win=False):
    st['running'] = False
    if uid in active_sockets:
        try: active_sockets[uid].disconnect()
        except: pass
        active_sockets.pop(uid, None)

    profit = st.get('balance', 0) - st.get('start_balance', 0)
    if win:
        send(uid,
            f"🎉 <b>Chúc mừng</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🎯 Đã đạt mục tiêu: <b>{st['target_balance']:,}đ</b>\n"
            f"💰 Số dư: <b>{st['balance']:,}đ</b>\n"
            f"📈 Lãi: <b>+{profit:,}đ</b>\n\n"
            f"<i>Chốt lãi thành công!</i>")
    elif reason:
        send(uid,
            f"🛑 <b>Dừng cược</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📋 {reason}\n"
            f"💰 Số dư: <b>{st.get('balance', 0):,}đ</b>\n"
            f"📉 P/L: <b>{profit:+,}đ</b>\n\n"
            f"<i>Chốt lỗ an toàn.</i>")

# ═══════════════ GROUP CHECKER ═══════════════
def group_checker():
    while True:
        time.sleep(45)
        for uid in list(user_states.keys()):
            st = user_states[uid]
            if not st.get('running'): continue
            m = is_group_member(uid)
            if m is False:
                st['running'] = False
                if uid in active_sockets:
                    try: active_sockets[uid].disconnect()
                    except: pass
                    active_sockets.pop(uid, None)
                send(uid,
                    "⚠️ <b>Bạn đã rời nhóm</b>\n"
                    "Tạm dừng hoạt động. Vui lòng tham gia lại để tiếp tục.",
                    kb=join_kb())

# ═══════════════ MAIN ═══════════════
if __name__ == "__main__":
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("❌ Chưa điền BOT_TOKEN!"); sys.exit(1)
    if not ADMIN_ID:
        print("⚠️ Chưa điền ADMIN_ID")

    print("=" * 50)
    print("🤖 Denius — TRỢ LÝ XINH ĐẸP")
    print("=" * 50)

    get_predictor('hu')  # warm up
    threading.Thread(target=group_checker, daemon=True).start()

    try: bot.delete_webhook()
    except: pass

    retry = 0
    while True:
        try:
            logger.info(f"[MAIN] polling (retry={retry})")
            bot.infinity_polling(timeout=60, long_polling_timeout=50, skip_pending=False)
        except KeyboardInterrupt:
            logger.info("[MAIN] User stopped"); break
        except Exception as e:
            retry += 1
            logger.error(f"[MAIN-CRASH] {e} | retry={retry}")
            time.sleep(min(60, 5 * retry))