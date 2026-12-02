# -*- coding: utf-8 -*-
"""
DENIUS Assistant — Trợ Lý Xinh Đẹp
- Bắt buộc join @deniusthongbao (nút xác nhận riêng)
- Toán HŨ 100% từ HTML + AI nâng cấp (adaptive weights)
- Fix gấp thếp chuẩn, không all-in
- Báo kết quả mọi phiên (không miss)
- 3 nút chính: Auto LC79 / Dự đoán / ADMIN HỖ TRỢ
"""
import telebot, requests, json, time, threading, hashlib, base64, os, logging, socketio, sys, atexit
from datetime import datetime
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from logging.handlers import RotatingFileHandler

# ═══════════════════════════════════════════
# CHỐNG CHẠY TRÙNG
# ═══════════════════════════════════════════
PID_FILE = os.path.expanduser("~/denius.pid")
if os.path.exists(PID_FILE):
    try:
        with open(PID_FILE) as f: old = int(f.read().strip())
        os.kill(old, 0); print("❌ Bot đang chạy."); sys.exit(1)
    except (OSError, ValueError): pass
with open(PID_FILE, "w") as f: f.write(str(os.getpid()))
atexit.register(lambda: os.remove(PID_FILE) if os.path.exists(PID_FILE) else None)

# ═══════════════════════════════════════════
# CẤU HÌNH — ĐIỀN VÀO
# ═══════════════════════════════════════════
BOT_TOKEN       = "8883133740:AAFE9D78KOoV_p_J-qJng3unLy94LJ93ND0"
ADMIN_ID        = 7749647263
ADMIN_USERNAME  = "@DENIUS09"
REQUIRED_GROUP  = "@deniusthongbao"
GROUP_LINK      = "https://t.me/deniusthongbao"

LOGIN_API = "https://apifo88daigia.tele68.com/api?c=3&un={u}&pw={p}&cp=R&cl=R&pf=web&at="
LOBBY_API = "https://wlb.tele68.com/v1/lobby/auth/login?cp=R&cl=R&pf=web&at="
HU_HIST_API = "https://wtx.tele68.com/v1/tx/sessions"
HU_HOST = "https://wtx.tele68.com"; HU_PATH = "tx"; HU_NS = "/tx"

MIN_BET     = 1000
PAYOUT_RATE = 0.98
MIN_RESERVE = 1000   # luôn giữ ≥ 1,000đ để không bao giờ all-in
BET_TIMEOUT = 120    # giây — auto dừng nếu treo

try:
    import websocket; WS_T = ["websocket", "polling"]
except: WS_T = ["polling"]

# ═══════════════════════════════════════════
# LOGGER
# ═══════════════════════════════════════════
logger = logging.getLogger("DENIUS")
logger.setLevel(logging.INFO)
fh = RotatingFileHandler(os.path.expanduser("~/denius.log"), maxBytes=5*1024*1024,
                         backupCount=2, encoding="utf-8")
fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
if not logger.handlers:
    logger.addHandler(fh); logger.addHandler(logging.StreamHandler(sys.stdout))
for n in ["engineio","socketio","urllib3","telebot"]:
    logging.getLogger(n).setLevel(logging.WARNING)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
DATA_DIR = os.path.expanduser("~")

user_states = {}
active_sockets = {}
bet_lock = threading.Lock()
predictors = {}

# ═══════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════
def md5_h(t): return hashlib.md5(t.encode()).hexdigest()
def safe_delete(msg):
    try: bot.delete_message(msg.chat.id, msg.message_id)
    except: pass
def send(uid, text, kb=None):
    try: return bot.send_message(uid, text, reply_markup=kb)
    except Exception as e: logger.warning(f"send {uid}: {e}")

def _fmoney(data):
    if isinstance(data, dict):
        for k in ["money","balance","coin","xu","vnd","amount","wallet","cash"]:
            if k in data and isinstance(data[k],(int,float,str)):
                try: return float(str(data[k]).replace(",","").replace(".",""))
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
            return {"token": r["token"], "nickname": "User", "money": r.get("money", 0)}
        sk = r["sessionKey"] + "=" * ((4 - len(r["sessionKey"]) % 4) % 4)
        nn = json.loads(base64.b64decode(sk)).get("nickname")
        r2 = requests.post(LOBBY_API, json={"nickName": nn, "accessToken": r["accessToken"]}, timeout=12).json()
        if not r2.get("token"): return {"_error": "Xác thực thất bại"}
        m = _fmoney(r2) or _fmoney(r) or 0
        return {"token": r2["token"], "nickname": nn, "money": int(m)}
    except Exception as e:
        logger.error(f"login: {e}")
        return {"_error": "Lỗi kết nối, thử lại sau"}

def is_group_member(uid):
    try:
        m = bot.get_chat_member(REQUIRED_GROUP, uid)
        return m.status in ('member', 'administrator', 'creator')
    except Exception as e:
        logger.warning(f"group check {uid}: {e}")
        return None

def fmt_money(n): return f"{int(n):,}đ"

# ═══════════════════════════════════════════
# THUẬT TOÁN HŨ — PORT 100% TỪ HTML
# ═══════════════════════════════════════════
def to_tx(r):
    s = str(r).upper().strip() if r is not None else ""
    if s in ('TAI','T','1'): return 'T'
    if s in ('XIU','X','0'): return 'X'
    return None
def to_txiu(v): return 'TAI' if v == 'T' else 'XIU'
def flip(v): return 'X' if v == 'T' else 'T'

def build_runs(res):
    if not res: return []
    runs = []; cur, cnt = res[0], 1
    for r in res[1:]:
        if r == cur: cnt += 1
        else: runs.append({'val': cur, 'len': cnt}); cur, cnt = r, 1
    runs.append({'val': cur, 'len': cnt}); return runs

def current_run(res):
    if not res: return {'val': None, 'len': 0}
    v = res[-1]; n = 1
    for i in range(len(res)-2, -1, -1):
        if res[i] == v: n += 1
        else: break
    return {'val': v, 'len': n}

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

def _cau_pat(res, pa, pb, conf, rule):
    runs = build_runs(res)
    if len(runs) < 5: return None, 0
    l5 = runs[-5:]; lens = [r['len'] for r in l5]
    if not all(l5[i]['val'] != l5[i-1]['val'] for i in range(1, 5)): return None, 0
    if lens == pa or lens == pb:
        lr = runs[-1]; exp = rule(lens[-2])
        return (flip(lr['val']) if lr['len'] >= exp else lr['val']), conf
    return None, 0

def cau_12(res): return _cau_pat(res, [1,2,1,2,1],[2,1,2,1,2], 65, lambda l: 2 if l==1 else 1)
def cau_21(res): return _cau_pat(res, [2,1,2,1,2],[1,2,1,2,1], 65, lambda l: 1 if l==2 else 2)
def cau_31(res): return _cau_pat(res, [3,1,3,1,3],[1,3,1,3,1], 64, lambda l: 1 if l==3 else 3)
def cau_13(res): return _cau_pat(res, [1,3,1,3,1],[3,1,3,1,3], 63, lambda l: 3 if l==1 else 1)
def cau_23(res): return _cau_pat(res, [2,3,2,3,2],[3,2,3,2,3], 63, lambda l: 3 if l==2 else 2)

def cau_dao_chieu(res):
    runs = build_runs(res)
    if len(runs) < 6: return None, 0
    l6 = runs[-6:]; p3, c3 = l6[:3], l6[3:]
    if sum(r['len'] for r in p3)/3 >= 3 and sum(r['len'] for r in c3)/3 <= 1.5:
        return flip(runs[-1]['val']), 62
    return None, 0

def markov2(res):
    if len(res) < 8: return None, 0
    m = {}
    for i in range(len(res)-2):
        k = res[i]+res[i+1]
        m.setdefault(k, {'T':0,'X':0}); m[k][res[i+2]] += 1
    n = len(res); k = res[n-2]+res[n-1]
    if k not in m: return None, 0
    e = m[k]; tot = e['T']+e['X']
    if not tot: return None, 0
    return ('T' if e['T']>=e['X'] else 'X'), round(100*max(e['T'],e['X'])/tot)

def markov1(res):
    if len(res) < 5: return None, 0
    tr = {'TT':0,'TX':0,'XT':0,'XX':0}
    for i in range(len(res)-1): tr[res[i]+res[i+1]] += 1
    last = res[-1]
    t = tr['TT'] if last=='T' else tr['XT']
    x = tr['TX'] if last=='T' else tr['XX']
    tot = t+x
    if not tot: return None, 0
    return ('T' if t>=x else 'X'), round(100*max(t,x)/tot)

def cau_chu_ky(res):
    if len(res) < 10: return None, 0
    n = len(res)
    for p in range(2, 11):
        if n < p*3: continue
        ck = min(p*3, n-p); h = 0
        for i in range(ck):
            if res[n-1-i] == res[n-1-i-p]: h += 1
        if h/ck >= 0.82: return res[n-p], 68 + round(p/2)
    return None, 0

def cau_mat_can_bang(res):
    w = res[-15:]
    if len(w) < 10: return None, 0
    r = w.count('T')/len(w)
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
    tot = t+x; p = 'T' if t>=x else 'X'
    return p, min(round(54 + 42*abs(t-x)/tot), 73)

def cau_streak_vs_avg(res):
    runs = build_runs(res)
    if len(runs) < 5: return None, 0
    lr = runs[-1]
    hist = [r for r in runs[:-1] if r['val'] == lr['val']]
    if not hist: return None, 0
    avg = sum(r['len'] for r in hist)/len(hist)
    return (flip(lr['val']), 64) if lr['len'] >= avg else (lr['val'], 57)

def cau_guong(res):
    if len(res) < 12: return None, 0
    w = res[-12:]; m = sum(1 for i in range(6) if w[i] != w[11-i])
    if m <= 1:
        mi = 11 - (len(res) % 12)
        if 0 <= mi < 12: return w[mi], 61
    return None, 0

def cau_nhip4(res):
    if len(res) < 12: return None, 0
    n = len(res); h = sum(1 for i in range(8) if res[n-1-i]==res[n-5-i])
    if h >= 6: return res[n-4], 66
    return None, 0

def cau_doi_nghich(res):
    w = res[-10:]
    if len(w) < 8: return None, 0
    if all(w[i] != w[i-1] for i in range(1, len(w))): return w[-1], 60
    return None, 0

# ═══ AI NÂNG CẤP — 3 phương pháp mới ═══
def cau_tam_giac(res):
    """Tam giác 1-2-3 ngược: T TT XXX T... → đảo chiều sắp tới"""
    runs = build_runs(res)
    if len(runs) < 3: return None, 0
    l3 = runs[-3:]
    if not all(l3[i]['val'] != l3[i-1]['val'] for i in range(1, 3)): return None, 0
    lens = [r['len'] for r in l3]
    if lens == [1,2,3] or lens == [3,2,1]:
        return flip(runs[-1]['val']), 72
    if lens == [2,4,6] or lens == [6,4,2]:
        return flip(runs[-1]['val']), 74
    return None, 0

def cau_volatility(res):
    """Độ biến động cao (nhiều đảo) → ưu tiên bẻ hướng"""
    w = res[-12:]
    if len(w) < 10: return None, 0
    flips = sum(1 for i in range(1, len(w)) if w[i] != w[i-1])
    ratio = flips / (len(w)-1)
    if ratio >= 0.7: return w[-1], 58   # theo xu hướng đảo
    if ratio <= 0.2: return flip(w[-1]), 64  # bệt sắp bẻ
    return None, 0

def cau_huan_luyen(res):
    """So sánh 10 phiên gần vs 10 phiên trước"""
    if len(res) < 20: return None, 0
    a = res[-10:]; b = res[-20:-10]
    t_a = a.count('T')/10; t_b = b.count('T')/10
    diff = t_a - t_b
    if abs(diff) >= 0.4:
        return ('T' if diff < 0 else 'X'), 66   # hồi quy
    return None, 0

# ═══════════════════════════════════════════
# ENSEMBLE + ADAPTIVE WEIGHTS
# ═══════════════════════════════════════════
ALGO_LIST = [
    ('markov2',       1.9, markov2),
    ('markov1',       1.7, markov1),
    ('chu_ky',        1.6, cau_chu_ky),
    ('cau_11',        1.5, cau_11),
    ('cau_22',        1.5, cau_22),
    ('cau_33',        1.4, cau_33),
    ('bet_dai_be',    1.4, cau_bet_dai_be),
    ('cau_12',        1.3, cau_12),
    ('cau_21',        1.3, cau_21),
    ('cau_31',        1.3, cau_31),
    ('cau_13',        1.2, cau_13),
    ('cau_23',        1.2, cau_23),
    ('streak_avg',    1.2, cau_streak_vs_avg),
    ('nhip4',         1.1, cau_nhip4),
    ('mat_can_bang',  1.1, cau_mat_can_bang),
    ('momentum',      1.0, cau_momentum),
    ('dao_chieu',     1.0, cau_dao_chieu),
    ('guong',         0.9, cau_guong),
    ('cau_bet',       0.8, cau_bet),
    ('doi_nghich',    0.8, cau_doi_nghich),
    ('tam_giac',      1.6, cau_tam_giac),
    ('volatility',    1.2, cau_volatility),
    ('huan_luyen',    1.5, cau_huan_luyen),
]

class Predictor:
    def __init__(self, game):
        self.game = game
        self.results = []
        self.records = []
        self.recent_sids = []
        self.pending = {}
        self.algo_stats = {name: {'wins': 0, 'total': 0} for name, _, _ in ALGO_LIST}
        self.load()

    def _file(self): return os.path.join(DATA_DIR, f"denius_{self.game}.json")

    def load(self):
        try:
            if os.path.exists(self._file()):
                with open(self._file()) as f: d = json.load(f)
                self.results = d.get('results', [])
                self.records = d.get('records', [])
                self.recent_sids = d.get('recent_sids', [])
                self.algo_stats = d.get('algo_stats', self.algo_stats)
                logger.info(f"[LEARN] {self.game}: {len(self.results)} results, {len(self.records)} records")
        except Exception as e: logger.error(f"load: {e}")

    def save(self):
        try:
            with open(self._file(), 'w') as f:
                json.dump({'results': self.results, 'records': self.records,
                           'recent_sids': self.recent_sids,
                           'algo_stats': self.algo_stats}, f)
        except Exception as e: logger.error(f"save: {e}")

    def seed(self):
        if self.results: return
        try:
            r = requests.get(HU_HIST_API, timeout=10, headers={"User-Agent":"Mozilla/5.0"})
            if r.status_code == 200:
                lst = sorted(r.json().get("list", []), key=lambda x: x.get("id", 0))
                for it in lst:
                    tx = to_tx(it.get("resultTruyenThong"))
                    if tx: self.results.append(tx)
                self.save()
                logger.info(f"[SEED] {self.game}: {len(self.results)}")
        except Exception as e: logger.error(f"seed: {e}")

    def _adaptive_weight(self, name, base_weight):
        s = self.algo_stats.get(name, {'wins':0,'total':0})
        if s['total'] < 8: return base_weight
        wr = s['wins'] / s['total']
        if wr >= 0.6: return base_weight * (1 + (wr - 0.5) * 1.5)
        if wr <= 0.4: return base_weight * (0.5 + wr)
        return base_weight

    def _ensemble(self):
        if len(self.results) < 3:
            cr = current_run(self.results)
            return cr['val'] or 'T', 50, {}
        contributions = {}
        t = x = 0
        for name, base_w, fn in ALGO_LIST:
            try: pred, conf = fn(self.results)
            except: continue
            if not pred or conf < 50: continue
            w = self._adaptive_weight(name, base_w)
            s = conf * w
            contributions[name] = (pred, conf)
            if pred == 'T': t += s
            else: x += s
        if t == 0 and x == 0:
            cr = current_run(self.results)
            return cr['val'] or 'T', 50, {}
        tot = t + x
        return ('T' if t >= x else 'X'), max(t,x)/tot*100, contributions

    def predict_for(self, sid):
        if sid in self.pending:
            p = self.pending[sid]
            return p['predicted'], p['confidence'], p['was_reversed']
        raw, conf, contributions = self._ensemble()
        is_rev = False
        # Meta-learning
        if len(self.records) >= 10:
            r10 = self.records[-10:]
            wr = sum(1 for r in r10 if r['is_correct']) / 10
            if wr < 0.42:
                raw = flip(raw); is_rev = True
        self.pending[sid] = {'predicted': raw, 'confidence': conf,
                              'was_reversed': is_rev, 'contributions': contributions}
        return raw, conf, is_rev

    def resolve(self, sid, actual_tx):
        if sid in self.recent_sids: return
        self.recent_sids.append(sid)
        if len(self.recent_sids) > 300: self.recent_sids = self.recent_sids[-300:]
        self.results.append(actual_tx)
        if len(self.results) > 250: self.results = self.results[-250:]
        if sid in self.pending:
            p = self.pending.pop(sid)
            correct = (p['predicted'] == actual_tx)
            # Update algo_stats
            for name, (pred, conf) in p.get('contributions', {}).items():
                s = self.algo_stats.setdefault(name, {'wins':0,'total':0})
                s['total'] += 1
                if pred == actual_tx: s['wins'] += 1
            self.records.append({'sid': sid, 'predicted': p['predicted'],
                                 'actual': actual_tx, 'is_correct': correct,
                                 'was_reversed': p['was_reversed'],
                                 'confidence': p['confidence']})
            if len(self.records) > 250: self.records = self.records[-250:]
        self.save()

    def analyze(self, loss_streak=0):
        """Trả về (stable, reason). Nhiều lớp bảo vệ."""
        if len(self.records) < 5: return True, "Khởi động"
        r10 = self.records[-10:]
        wr10 = sum(1 for r in r10 if r['is_correct']) / len(r10)
        r20 = self.records[-20:] if len(self.records) >= 20 else self.records
        wr20 = sum(1 for r in r20 if r['is_correct']) / len(r20)
        consec_loss = 0
        for r in reversed(self.records):
            if not r['is_correct']: consec_loss += 1
            else: break
        trend = wr10 - wr20
        avg_conf = sum(r['confidence'] for r in r10) / 10 if r10 else 50

        if consec_loss >= 5: return False, f"Thua liên tiếp {consec_loss} phiên"
        if wr10 < 0.32: return False, f"Hiệu suất 10 phiên: {wr10*100:.0f}%"
        if wr10 < 0.42 and trend < -0.15: return False, "Xu hướng giảm mạnh"
        if avg_conf < 45 and wr10 < 0.5: return False, "AI thiếu tự tin"
        if loss_streak >= 4: return False, f"Gấp thếp ×{2**loss_streak} quá sâu"
        return True, "Ổn định"

def get_predictor(game='hu'):
    if game not in predictors:
        predictors[game] = Predictor(game)
        predictors[game].seed()
    return predictors[game]

# ═══════════════════════════════════════════
# UI HELPERS
# ═══════════════════════════════════════════
def join_kb():
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(InlineKeyboardButton("📢 Tham gia @deniusthongbao", url=GROUP_LINK))
    kb.add(InlineKeyboardButton("✅ Tôi đã tham gia", callback_data="joined_ok"))
    return kb

def main_kb():
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(InlineKeyboardButton("🎰 Auto cược LC79", callback_data="mode_auto"),
           InlineKeyboardButton("🔮 Dự đoán",       callback_data="mode_pred"))
    kb.add(InlineKeyboardButton("👤 ADMIN HỖ TRỢ", url=f"https://t.me/{ADMIN_USERNAME.replace('@','')}"))
    return kb

def prompt_join(uid):
    send(uid,
        "🏛️ <b>DENIUS ASSISTANT</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Để sử dụng dịch vụ, vui lòng tham gia nhóm:\n"
        f"📢 <b>{REQUIRED_GROUP}</b>\n\n"
        "<i>Sau khi tham gia, bấm nút xác nhận.</i>",
        kb=join_kb())

def main_menu(uid, name="bạn"):
    send(uid,
        f"🏛️ <b>DENIUS ASSISTANT</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"Xin chào <b>{name}</b> 👋\n"
        f"Tôi là trợ lý AI của bạn.\n\n"
        f"Vui lòng chọn chức năng:",
        kb=main_kb())

# ═══════════════════════════════════════════
# STATE
# ═══════════════════════════════════════════
def get_state(uid):
    if uid not in user_states: user_states[uid] = {}
    return user_states[uid]

# ═══════════════════════════════════════════
# HANDLERS
# ═══════════════════════════════════════════
@bot.message_handler(commands=['start','menu'])
def cmd_start(msg):
    uid = msg.chat.id
    st = get_state(uid)
    if st.get('running'):
        return show_status(uid)
    m = is_group_member(uid)
    if m is None:
        return send(uid, "⚠️ Không thể kiểm tra nhóm. Vui lòng thử lại sau ít phút.")
    if m is False:
        return prompt_join(uid)
    main_menu(uid, msg.from_user.first_name)

@bot.callback_query_handler(func=lambda c: c.data == "joined_ok")
def cb_joined(cq):
    uid = cq.from_user.id
    try: bot.answer_callback_query(cq.id)
    except: pass
    m = is_group_member(uid)
    if m is None:
        return send(uid, "⚠️ Không thể kiểm tra. Vui lòng thử lại.")
    if m is False:
        try: bot.answer_callback_query(cq.id, "❌ Bạn chưa tham gia nhóm!", show_alert=True)
        except: pass
        return
    try: bot.delete_message(cq.message.chat.id, cq.message.message_id)
    except: pass
    main_menu(uid, cq.from_user.first_name)

@bot.callback_query_handler(func=lambda c: c.data in ("mode_auto","mode_pred"))
def cb_mode(cq):
    uid = cq.from_user.id
    try: bot.answer_callback_query(cq.id)
    except: pass
    m = is_group_member(uid)
    if m is None:
        return send(uid, "⚠️ Không thể kiểm tra nhóm.")
    if m is False:
        return prompt_join(uid)

    st = get_state(uid)
    mode = 'auto' if cq.data == 'mode_auto' else 'pred'
    st['mode'] = mode

    if st.get('token'):
        if mode == 'auto': return ask_bet_amount(uid)
        else: return start_prediction_mode(uid)

    st['step'] = 'await_username'
    label = "Auto cược LC79" if mode == 'auto' else "Dự đoán"
    send(uid,
        f"🔐 <b>Đăng nhập — {label}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"Vui lòng gửi <b>tên đăng nhập</b>.\n"
        f"<i>Tin nhắn sẽ được xoá tự động.</i>")

@bot.message_handler(commands=['stop'])
def cmd_stop(msg):
    uid = msg.chat.id
    st = get_state(uid)
    if not st.get('running'): return send(uid, "ℹ️ Không có phiên đang chạy.")
    stop_session(uid, st, "Người dùng dừng")

@bot.message_handler(commands=['status'])
def cmd_status(msg):
    show_status(msg.chat.id)

@bot.message_handler(commands=['help'])
def cmd_help(msg):
    send(msg.chat.id,
        "💡 <b>Hướng dẫn</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "/start  — Mở menu\n"
        "/status — Trạng thái phiên\n"
        "/stop   — Dừng phiên\n"
        "/help   — Trợ giúp")

def show_status(uid):
    st = user_states.get(uid, {})
    if not st.get('running'):
        return send(uid, "ℹ️ Không có phiên đang chạy.")
    mode = st.get('mode', 'auto')
    if mode == 'pred':
        return show_prediction(uid)
    bal = st.get('balance', 0)
    tgt = st.get('target_balance', 0)
    base = st.get('base_bet', 0)
    ls = st.get('loss_streak', 0)
    nxt = base * (2 ** ls)
    pl = bal - st.get('start_balance', bal)
    status = "🟡 AI tạm dừng" if st.get('paused') else "🟢 Đang chạy"
    send(uid,
        f"📊 <b>TRẠNG THÁI</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💰 Số dư     <b>{bal:,}đ</b>\n"
        f"🎯 Mục tiêu  <b>{tgt:,}đ</b>\n"
        f"💵 Cược      <b>{base:,}đ</b>\n"
        f"🔁 Cấp ×{2**ls}   →  <b>{nxt:,}đ</b>\n"
        f"📈 P/L       <b>{pl:+,}đ</b>\n"
        f"⚙️ {status}")

@bot.message_handler(func=lambda m: m.text and not m.text.startswith('/'))
def handle_text(msg):
    uid = msg.chat.id
    st = get_state(uid)
    step = st.get('step')
    text = msg.text.strip()

    m = is_group_member(uid)
    if m is False:
        safe_delete(msg); return prompt_join(uid)
    if m is None:
        safe_delete(msg); return send(uid, "⚠️ Không thể kiểm tra nhóm.")

    if step == 'await_username':
        safe_delete(msg)
        st['username'] = text
        st['step'] = 'await_password'
        return send(uid, "✅ Đã nhận tên đăng nhập.\n\nVui lòng gửi <b>mật khẩu</b>.")

    if step == 'await_password':
        safe_delete(msg)
        u, pw = st.get('username'), text
        if not u:
            st['step'] = 'await_username'
            return send(uid, "⚠️ Thiếu tên đăng nhập. Gửi lại:")
        send(uid, "🔄 Đang đăng nhập...")
        r = lc_login(u, pw)
        if '_error' in r:
            st['step'] = 'await_password'
            return send(uid, f"❌ {r['_error']}\n\nGửi lại mật khẩu:")
        st['token'] = r['token']; st['nickname'] = r['nickname']
        st['balance'] = r['money']; st['start_balance'] = r['money']
        mode = st.get('mode', 'auto')
        if mode == 'auto':
            ask_bet_amount(uid)
        else:
            start_prediction_mode(uid)
        return

    if step == 'await_bet':
        try: bet = int(text.replace(',','').replace('.',''))
        except: return send(uid, "⚠️ Số không hợp lệ. Nhập lại:")
        if bet < MIN_BET: return send(uid, f"⚠️ Tối thiểu {MIN_BET:,}đ. Nhập lại:")
        if bet > st['balance']: return send(uid, f"⚠️ Vượt số dư ({st['balance']:,}đ). Nhập lại:")
        st['base_bet'] = bet
        st['step'] = 'await_target'
        return send(uid,
            f"✅ Cược mỗi phiên: <b>{bet:,}đ</b>\n\n"
            f"Nhập <b>số dư mục tiêu</b> (VD: 500000).\n"
            f"<i>Bot dừng khi số dư đạt mức này.</i>")

    if step == 'await_target':
        try: target = int(text.replace(',','').replace('.',''))
        except: return send(uid, "⚠️ Số không hợp lệ. Nhập lại:")
        if target <= st['balance']:
            return send(uid, f"⚠️ Mục tiêu phải > số dư ({st['balance']:,}đ). Nhập lại:")
        st['target_balance'] = target
        st['running'] = True; st['step'] = 'running'
        st['loss_streak'] = 0; st['paused'] = False
        st['pending_bet'] = None; st['total_profit'] = 0
        send(uid,
            f"🚀 <b>BẮT ĐẦU</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💵 Cược      <b>{st['base_bet']:,}đ</b>\n"
            f"🎯 Mục tiêu  <b>{target:,}đ</b>\n"
            f"💰 Số dư     <b>{st['balance']:,}đ</b>\n\n"
            f"<i>Đang kết nối bàn...</i>")
        threading.Thread(target=start_auto_ws, args=(uid,), daemon=True).start()
        return

def ask_bet_amount(uid):
    st = get_state(uid)
    st['step'] = 'await_bet'
    send(uid,
        f"💵 <b>MỨC CƯỢC</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 <b>{st.get('nickname')}</b>\n"
        f"💰 Số dư: <b>{st.get('balance',0):,}đ</b>\n\n"
        f"Nhập số tiền cược mỗi phiên.\n"
        f"<i>Tối thiểu {MIN_BET:,}đ</i>")

def start_prediction_mode(uid):
    st = get_state(uid)
    st['running'] = True
    st['step'] = 'running'
    st['mode'] = 'pred'
    send(uid,
        f"🔮 <b>CHẾ ĐỘ DỰ ĐOÁN</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>{st.get('nickname')}</b>\n"
        f"<i>AI đang phân tích dữ liệu...</i>")
    threading.Thread(target=start_pred_ws, args=(uid,), daemon=True).start()

def show_prediction(uid):
    st = get_state(uid)
    if not st.get('running'): return send(uid, "ℹ️ Không có phiên dự đoán.")
    p = predictors.get('hu')
    if not p: return send(uid, "⚠️ AI chưa sẵn sàng.")
    cur = p.pending.get(st.get('session_id',''), None)
    if cur:
        em = "🔵" if cur['predicted'] == 'T' else "🔴"
        side = "TÀI" if cur['predicted'] == 'T' else "XỈU"
        rev = " <i>(đảo)</i>" if cur['was_reversed'] else ""
        pred_line = f"{em} <b>{side}</b>{rev} · {cur['confidence']:.0f}%"
    else:
        pred_line = "<i>Đang phân tích...</i>"
    r10 = p.records[-10:]
    wr = sum(1 for r in r10 if r['is_correct']) / len(r10) * 100 if r10 else 0
    send(uid,
        f"🔮 <b>DỰ ĐOÁN</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Phiên: <b>#{st.get('session_id','?')}</b>\n"
        f"➡️ Dự đoán: {pred_line}\n"
        f"📊 Độ chính xác 10 phiên: <b>{wr:.0f}%</b>")

# ═══════════════════════════════════════════
# TIMEOUT CHECKER
# ═══════════════════════════════════════════
def bet_timeout_checker():
    while True:
        time.sleep(15)
        for uid, st in list(user_states.items()):
            pb = st.get('pending_bet')
            if pb and (time.time() - pb['started_at']) > BET_TIMEOUT:
                logger.warning(f"bet timeout {uid} sid={pb['sid']}")
                st['pending_bet'] = None
                send(uid,
                    f"⚠️ <b>Phiên #{pb['sid']} không có kết quả</b>\n"
                    f"Bot tiếp tục phiên sau.")

# ═══════════════════════════════════════════
# AUTO WEBSOCKET
# ═══════════════════════════════════════════
def start_auto_ws(uid):
    st = user_states.get(uid)
    if not st or not st.get('token'): return
    if uid in active_sockets:
        try: active_sockets[uid].disconnect()
        except: pass
    sio = socketio.Client(reconnection=True, reconnection_attempts=999, reconnection_delay=3)
    active_sockets[uid] = sio
    p = get_predictor('hu')

    @sio.event(namespace=HU_NS)
    def connect():
        if st.get('running'): send(uid, "🟢 <b>Đã kết nối bàn chơi</b>")

    @sio.on("new-session", namespace=HU_NS)
    def on_new(data):
        if not st.get('running'): return
        sid = str(data.get("id") or data.get("sessionId") or "").strip()
        if not sid: return
        st['session_id'] = sid
        p.predict_for(sid)
        logger.info(f"[NEW] {uid} sid={sid}")

    @sio.on("tick-update", namespace=HU_NS)
    def on_tick(data):
        if not st.get('running'): return
        if data.get("state") != "BETTING": return
        if st.get('paused'): return
        with bet_lock:
            # Timeout pending bet
            pb = st.get('pending_bet')
            if pb:
                if (time.time() - pb['started_at']) > BET_TIMEOUT:
                    st['pending_bet'] = None
                else:
                    return
            sid = st.get('session_id')
            if not sid: return
            if sid in p.pending:
                pred = p.pending[sid]['predicted']
                conf = p.pending[sid]['confidence']
                rev  = p.pending[sid]['was_reversed']
            else:
                pred, conf, rev = p.predict_for(sid)
            base = st.get('base_bet', MIN_BET)
            ls   = st.get('loss_streak', 0)
            bet  = base * (2 ** ls)
            bal  = st.get('balance', 0)
            # ── KHÔNG ALL-IN ──
            if bal < bet + MIN_RESERVE:
                threading.Thread(target=stop_session,
                    args=(uid, st, "Không đủ vốn cược phiên tiếp theo"), daemon=True).start()
                return
            try:
                sio.emit("bet", {"type": to_txiu(pred), "amount": bet}, namespace=HU_NS)
            except Exception as e:
                logger.error(f"emit {uid}: {e}"); return
            st['pending_bet'] = {'sid': sid, 'amount': bet, 'predict': pred,
                                  'confidence': conf, 'was_reversed': rev,
                                  'started_at': time.time()}
        em = "🔵" if pred == 'T' else "🔴"
        rv = " <i>(đảo)</i>" if rev else ""
        send(uid,
            f"🎯 <b>Phiên #{sid}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💵 Cược: <b>{bet:,}đ</b>\n"
            f"🎲 Chọn: {em} <b>{to_txiu(pred)}</b>{rv}\n"
            f"📊 Số dư: {bal:,}đ")

    @sio.on("bet-result", namespace=HU_NS)
    def on_bet_result(data):
        if "postBalance" in data:
            st['balance'] = data["postBalance"]
        if data.get("success") is False:
            logger.warning(f"bet fail {uid}: {data}")
            st['pending_bet'] = None

    @sio.on("session-result", namespace=HU_NS)
    def on_result(data):
        if not st.get('running'): return
        sid = str(data.get("id") or data.get("sessionId") or "").strip()
        raw = data.get("resultTruyenThong") or data.get("result") or ""
        actual_tx = to_tx(raw)
        if "postBalance" in data: st['balance'] = data["postBalance"]
        if not actual_tx:
            logger.warning(f"[{uid}] unknown result {raw}"); return
        p.resolve(sid, actual_tx)
        pb = st.get('pending_bet')
        if not pb or pb['sid'] != sid: return

        bet = pb['amount']; pred = pb['predict']
        won = (pred == actual_tx)
        actual_txiu = to_txiu(actual_tx)
        em = "🔵" if actual_txiu == "TAI" else "🔴"
        st['pending_bet'] = None
        st['last_result_sid'] = sid

        if won:
            st['loss_streak'] = 0
            pnl = int(bet * PAYOUT_RATE)
            st['total_profit'] = st.get('total_profit', 0) + pnl
            send(uid,
                f"✅ <b>THẮNG</b> — Phiên #{sid}\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🎲 KQ: {em} <b>{actual_txiu}</b>\n"
                f"💰 <b>+{pnl:,}đ</b>\n"
                f"💼 Số dư: <b>{st['balance']:,}đ</b>")
        else:
            st['loss_streak'] = st.get('loss_streak', 0) + 1
            st['total_profit'] = st.get('total_profit', 0) - bet
            send(uid,
                f"❌ <b>THUA</b> — Phiên #{sid}\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🎲 KQ: {em} <b>{actual_txiu}</b>\n"
                f"💰 <b>-{bet:,}đ</b>\n"
                f"💼 Số dư: <b>{st['balance']:,}đ</b>")

        # Check win target
        if st['balance'] >= st['target_balance']:
            return stop_session(uid, st, None, win=True)

        # Check next bet afford
        nxt = st['base_bet'] * (2 ** st['loss_streak'])
        if st['balance'] < nxt + MIN_RESERVE:
            return stop_session(uid, st, "Không đủ vốn cược phiên tiếp theo")

        # AI stability
        stable, reason = p.analyze(st['loss_streak'])
        if stable and st.get('paused'):
            st['paused'] = False
            send(uid, "🟢 <b>AI báo ổn định</b> — Tiếp tục cược.")
        elif not stable and not st.get('paused'):
            st['paused'] = True
            send(uid,
                f"🟡 <b>AI TẠM DỪNG</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"📋 {reason}\n"
                f"<i>Chờ tín hiệu tốt hơn...</i>")

    try:
        sio.connect(HU_HOST, socketio_path=HU_PATH, namespaces=[HU_NS],
                    transports=WS_T, auth={"token": st['token']}, wait_timeout=20,
                    headers={"User-Agent": "Mozilla/5.0", "Origin": "https://lc79b.bet"})
        while st.get('running') and sio.connected:
            sio.sleep(1)
    except Exception as e:
        logger.error(f"ws {uid}: {e}")
        if st.get('running'):
            send(uid, "⚠️ Mất kết nối bàn. Nhấn /start để thử lại.")
            st['running'] = False

# ═══════════════════════════════════════════
# PREDICTION WEBSOCKET (read-only)
# ═══════════════════════════════════════════
def start_pred_ws(uid):
    st = user_states.get(uid)
    if not st or not st.get('token'): return
    if uid in active_sockets:
        try: active_sockets[uid].disconnect()
        except: pass
    sio = socketio.Client(reconnection=True, reconnection_attempts=999, reconnection_delay=3)
    active_sockets[uid] = sio
    p = get_predictor('hu')

    @sio.on("new-session", namespace=HU_NS)
    def on_new(data):
        if not st.get('running'): return
        sid = str(data.get("id") or data.get("sessionId") or "").strip()
        if not sid: return
        st['session_id'] = sid
        pred, conf, rev = p.predict_for(sid)
        em = "🔵" if pred == "T" else "🔴"
        side = "TÀI" if pred == "T" else "XỈU"
        rv = " <i>(đảo)</i>" if rev else ""
        r10 = p.records[-10:]
        wr = sum(1 for r in r10 if r['is_correct']) / len(r10) * 100 if r10 else 0
        send(uid,
            f"🔮 <b>Phiên #{sid}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"➡️ Dự đoán: {em} <b>{side}</b>{rv}\n"
            f"📊 Tin cậy: <b>{conf:.0f}%</b>\n"
            f"🎯 Đúng 10 phiên: <b>{wr:.0f}%</b>")

    @sio.on("session-result", namespace=HU_NS)
    def on_result(data):
        if not st.get('running'): return
        sid = str(data.get("id") or data.get("sessionId") or "").strip()
        raw = data.get("resultTruyenThong") or data.get("result") or ""
        tx = to_tx(raw)
        if not tx: return
        p.resolve(sid, tx)

    try:
        sio.connect(HU_HOST, socketio_path=HU_PATH, namespaces=[HU_NS],
                    transports=WS_T, auth={"token": st['token']}, wait_timeout=20,
                    headers={"User-Agent": "Mozilla/5.0", "Origin": "https://lc79b.bet"})
        while st.get('running') and sio.connected:
            sio.sleep(1)
    except Exception as e:
        logger.error(f"pred ws {uid}: {e}")
        if st.get('running'):
            send(uid, "⚠️ Mất kết nối. Nhấn /start để thử lại.")
            st['running'] = False

# ═══════════════════════════════════════════
# STOP SESSION
# ═══════════════════════════════════════════
def stop_session(uid, st, reason, win=False):
    st['running'] = False
    st['pending_bet'] = None
    if uid in active_sockets:
        try: active_sockets[uid].disconnect()
        except: pass
        active_sockets.pop(uid, None)
    if st.get('mode') == 'pred':
        return send(uid, "🔮 <b>Đã dừng chế độ dự đoán.</b>")
    profit = st.get('balance', 0) - st.get('start_balance', 0)
    if win:
        send(uid,
            f"🎉 <b>CHÚC MỪNG</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🎯 Đạt mục tiêu: <b>{st['target_balance']:,}đ</b>\n"
            f"💼 Số dư: <b>{st['balance']:,}đ</b>\n"
            f"📈 Lãi: <b>+{profit:,}đ</b>\n\n"
            f"<i>Chốt lãi thành công!</i>")
    else:
        send(uid,
            f"🛑 <b>DỪNG CƯỢC</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📋 {reason}\n"
            f"💼 Số dư: <b>{st.get('balance',0):,}đ</b>\n"
            f"📉 P/L: <b>{profit:+,}đ</b>\n\n"
            f"<i>Chốt lỗ an toàn.</i>")

# ═══════════════════════════════════════════
# GROUP MONITOR
# ═══════════════════════════════════════════
def group_monitor():
    while True:
        time.sleep(60)
        for uid, st in list(user_states.items()):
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
                    "Phiên đã dừng. Vui lòng tham gia lại.",
                    kb=join_kb())

# ═══════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════
if __name__ == "__main__":
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("❌ Chưa điền BOT_TOKEN!"); sys.exit(1)
    if not ADMIN_ID:
        print("⚠️ Chưa điền ADMIN_ID")

    print("=" * 50)
    print("🏛️  DENIUS ASSISTANT")
    print("=" * 50)
    print(f"👤 Admin: {ADMIN_USERNAME}")
    print(f"📢 Group: {REQUIRED_GROUP}")

    get_predictor('hu')
    threading.Thread(target=group_monitor, daemon=True).start()
    threading.Thread(target=bet_timeout_checker, daemon=True).start()

    try: bot.delete_webhook()
    except: pass

    retry = 0
    while True:
        try:
            logger.info(f"[MAIN] polling (retry={retry})")
            bot.infinity_polling(timeout=60, long_polling_timeout=50, skip_pending=False)
        except KeyboardInterrupt:
            break
        except Exception as e:
            retry += 1
            logger.error(f"[CRASH] {e} | retry={retry}")
            time.sleep(min(60, 5*retry))
