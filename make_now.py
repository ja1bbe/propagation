# -*- coding: utf-8 -*-
"""
抜き取りのたびに、「いま」のまとめを data/summary/now.json に書き出す。
宇宙天気の通知メール（ja1bbe-iono の sw_alert.py）と、宇宙天気ナウキャストのページが読む。

  recent ：直近3時間に、日本の局が受信できたエンティティ（バンドごと）
           ・all：そのバンドで受信できたすべてのエンティティ（cty.json の番号）
           ・日本の局2局以上（または2つ以上のコールエリア）が受信したもの。1局だけの報告は、抜き取り3回以上で、
             160m・80m・60m では短経路か長経路の半分以上が夜のときだけ
           ・160m・80m・60m は、日本側の太陽高度が +5° 以上（はっきり昼）の受信を、局数にかかわらず載せない
             （読み違いや、ありえない受信の報告を除くため。日の出・日没の前後のグレイラインの受信は残る）
           ・ただし、同じエンティティ×バンドを日本の局が DXクラスターでスポットしていて、抜き取りの前後20分に入っていれば、
             1局1回の受信でも採る（spot の印を付ける）
           ・「最近の日本の記録ではまれ」なものを先に、残りを遠い順に、各バンド最大8つ
  outlook：これから3時間の見通し（過去の記録の部分だけ。宇宙天気による補正は、読む側が最新の値で行う）
           ・直近28日間の集計（paths.json）で、これからの3時間のいずれかに受信の割合が3割以上、
             かつ受信できた日が3日以上のエンティティ
           ・まれなものを先に、各バンド最大8つ
  modes  ：FT8 以外のモードの「いま」（直近3時間。2026-12-28 追加）。ナウキャストのページの先頭でモードを選ぶと出る
           ・CW.tx  ：日本の局の CW を、海外のスキマーが聞き取ったエンティティ（RBN、rbn_collect.py の記録）
           ・CW.rx  ：海外の局の CW を、日本のスキマーが聞き取ったエンティティ
           ・CW.bcn ：国際ビーコン JA2IGY を聞き取ったスキマーのエンティティ
           ・CW.spot・SSB.spot：日本の局が DXクラスターでスポットした相手（モードはコメントか周波数から推定）
           いずれも、遠い順に各バンド最大12。件数（n）と、聞き取った局の数（sk）、SNR の最良（スキマーの値。FT8 とは測る幅が違う）
  score  ：見通しの採点。毎時最初の抜き取りで出した見通しを3時間後に、実際の受信と突き合わせる。
           比較のため、「直近3時間に受信できたものは、次の3時間にも受信できる」という単純な見込み（持続）も
           同じように採点する。日ごとの合計を data/summary/outlook_score.json に残す。

  muf1   ：電波で測る 1 ホップの MUF（2027-01-01 追加）。日本から 800〜3,500 km（F 層で 1 回反射する距離）の相手と、
           FT8 で届いている（受信・送信のどちらでも、報告 2 件以上）いちばん高いバンドの周波数 [MHz]。
           反射点は日本から 400〜1,750 km の上空なので、日本の近くの電離層の濃さの目安になる。抜き取りごとに記録し
           （data/summary/muf1_hist.json、35日分）、直近28日間の同じ時間帯（日本時間）の中央値と比べる。
           10m（28MHz）より上は調べないので、昼の「28」は「28MHz 以上」の意味。

「まれ」：直近28日間の集計で、そのエンティティ×バンドの受信の割合（24時間分）の合計が小さいもの
         （1時間ごとの割合を 0〜10 で表した値の合計が 4 以下、または記録なし）。
         DXCC として珍しいという意味ではなく、「最近の日本の記録ではまれ」という意味。

  python make_now.py
"""
import csv, glob, gzip, json, math, os, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get('RESEARCH_DIR') or os.path.join(ROOT, 'data')
SUMDIR = os.path.join(BASE, 'summary')
PATHS = os.path.join(SUMDIR, 'paths.json')
OUT = os.path.join(SUMDIR, 'now.json')
HIST = os.path.join(SUMDIR, 'outlook_hist.json')
SCORE = os.path.join(SUMDIR, 'outlook_score.json')
MAP = os.path.join(ROOT, 'adif_cty.json')
CTY_URL = 'https://raw.githubusercontent.com/ja1bbe/ja1bbe-iono/main/docs/cty.json'
BANDS = ['160m', '80m', '60m', '40m', '30m', '20m', '17m', '15m', '12m', '10m', '6m']
JA_POS = (35.7, 139.7)
TOP = 8
RARE_MAX = 4          # 受信の割合の合計（0〜10 × 24時間）がこれ以下なら「まれ」
OUT_RATE = 3          # 見通し：受信の割合 3割以上
OUT_DAYS = 3          # 見通し：受信できた日 3日以上
SCORE_DAYS = 3650     # 採点の記録を残す日数（論文の比較に使うので消さない。2026-11-29 に60日から変更）

now = datetime.now(timezone.utc)

def rdig(c):
    return 10 if c == 'A' else int(c) if c.isdigit() else 0

def dist_km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    c = math.sin(la1) * math.sin(la2) + math.cos(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return 6371.0 * math.acos(max(-1.0, min(1.0, c)))

def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default

adif = {int(k): v for k, v in load_json(MAP, {}).items()}
try:
    CTY = json.loads(urllib.request.urlopen(urllib.request.Request(CTY_URL, headers={'User-Agent': 'ja1bbe-propagation/1.0'}), timeout=30).read())
except Exception as e:
    print('cty.json を読めませんでした：', e)
    CTY = None
SUM = load_json(PATHS, None)
JAPAN = None
if CTY:
    for i, e in enumerate(CTY['ent']):
        if e[0] == 'Japan':
            JAPAN = i

def ent_info(i):
    if not CTY or i is None or i >= len(CTY['ent']):
        return None, None
    e = CTY['ent'][i]
    return e[0], round(dist_km(JA_POS, (e[1], e[2])))

def rarity(i, band):
    """直近28日間の受信の割合の合計（0〜240）。記録がなければ 0"""
    if not SUM:
        return 0
    d = SUM.get('e', {}).get(str(i), {}).get(band)
    if not d or 'r' not in d:
        return 0
    return sum(rdig(c) for c in d['r'])

# ---- 抜き取りの記録を読む（時刻の範囲を指定）
def sample_time(sid):
    try:
        return datetime.strptime(sid[:12], '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
    except ValueError:
        return None

LOW = ('160m', '80m', '60m')
_DAY = {}
def day_sample(st):
    if st not in _DAY:
        _DAY[st] = sun_elev(JA_POS[0], JA_POS[1], st + timedelta(minutes=4)) >= 5
    return _DAY[st]

def read_rx(t0, t1):
    """t0〜t1 に始まった抜き取りの受信（RX）の記録。{band: {cty番号: {s:抜き取りの集合, ja:最大の日本の局数, snr:最良}}} と抜き取りの数"""
    out = {b: {} for b in BANDS}
    sids = set()
    day = t0.date()
    while day <= t1.date():
        for path in sorted(glob.glob(os.path.join(BASE, 'pskr', f'{day:%Y}', f'{day:%m}', f'{day:%d}', '*.csv.gz'))):
            name = os.path.basename(path)[:4]
            try:
                ft = datetime(day.year, day.month, day.day, int(name[:2]), int(name[2:]), tzinfo=timezone.utc)
            except ValueError:
                continue
            if ft < t0 - timedelta(minutes=20) or ft > t1 + timedelta(minutes=20):
                continue
            with gzip.open(path, 'rt', encoding='utf-8') as f:
                for r in csv.DictReader(f):
                    st = sample_time(r.get('sample_id', ''))
                    if not st or st < t0 or st >= t1:
                        continue
                    sids.add(r['sample_id'])
                    if r.get('dir') != 'RX' or r.get('band') not in out:
                        continue
                    # ローバンドは、日本側がはっきり昼（太陽高度 +5° 以上）の抜き取りの報告を、局数にかかわらず使わない
                    if r['band'] in LOW and day_sample(st):
                        continue
                    try:
                        i = adif.get(int(r['dx_dxcc']))
                    except (TypeError, ValueError):
                        continue
                    if i is None or i == JAPAN:
                        continue
                    x = out[r['band']].setdefault(i, {'s': set(), 'ja': 0, 'snr': -99.0, 'areas': set(), 'last': st, 'times': set(), 'fields': set()})
                    x['s'].add(r['sample_id'])
                    x['times'].add(st)
                    x['areas'].add(r.get('ja_area'))
                    if (r.get('dx_field') or '').strip():
                        x['fields'].add(r['dx_field'].strip().upper())
                    if st > x['last']:
                        x['last'] = st
                    try:
                        x['ja'] = max(x['ja'], int(r.get('n_ja') or 0))
                    except ValueError:
                        pass
                    try:
                        x['snr'] = max(x['snr'], float(r.get('snr_p90') or -99))
                    except ValueError:
                        pass
        day += timedelta(days=1)
    return out, len(sids)

# ---- 太陽の高さと経路の暗さ（1局だけの報告を、物理の条件で確かめるため）
R = math.pi / 180
def sun_elev(la, lo, t):
    d = (t - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400
    g = (357.529 + 0.98560028 * d) * R; q = 280.459 + 0.98564736 * d
    L = (q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) * R; e = (23.439 - 0.00000036 * d) * R
    ra = math.atan2(math.cos(e) * math.sin(L), math.cos(L)); dec = math.asin(math.sin(e) * math.sin(L))
    gm = (18.697374558 + 24.06570982441908 * d) % 24; ha = (gm * 15 + lo) * R - ra
    return math.asin(math.sin(la * R) * math.sin(dec) + math.cos(la * R) * math.cos(dec) * math.cos(ha)) / R
def dark_frac(b, t, long_path=False, n=60):
    # 日本（JA_POS）から相手の代表位置までの短経路・長経路のうち、太陽高度 −6° 以下の割合
    la1, lo1, la2, lo2 = JA_POS[0] * R, JA_POS[1] * R, b[0] * R, b[1] * R
    p1 = (math.cos(la1) * math.cos(lo1), math.cos(la1) * math.sin(lo1), math.sin(la1))
    p2 = (math.cos(la2) * math.cos(lo2), math.cos(la2) * math.sin(lo2), math.sin(la2))
    dot = max(-1.0, min(1.0, sum(u * v for u, v in zip(p1, p2)))); ang = math.acos(dot)
    w = [v - dot * u for u, v in zip(p1, p2)]; nw = math.sqrt(sum(c * c for c in w)) or 1.0; w = [c / nw for c in w]
    span = -(2 * math.pi - ang) if long_path else ang
    dk = 0
    for k in range(n + 1):
        a_ = span * k / n
        p = [math.cos(a_) * u + math.sin(a_) * v for u, v in zip(p1, w)]
        if sun_elev(math.asin(p[2]) / R, math.atan2(p[1], p[0]) / R, t) < -6:
            dk += 1
    return dk / (n + 1)

# ---- DXクラスターの日本の局のスポット（cluster_collect.py の記録。ent は cty.json の番号）
_SPOTS = None
def spots():
    global _SPOTS
    if _SPOTS is None:
        _SPOTS = {}
        for path in sorted(glob.glob(os.path.join(BASE, 'cluster', '*.csv')))[-2:]:
            try:
                with open(path, encoding='utf-8') as f:
                    for r in csv.DictReader(f):
                        try:
                            t = datetime.strptime(r['time_utc'], '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
                            _SPOTS.setdefault((r['band'], int(r['ent'])), []).append(t)
                        except (KeyError, ValueError):
                            continue
            except OSError:
                continue
    return _SPOTS

def spotted(x, band, ent):
    # 同じエンティティ×バンドを、日本の局が DXクラスターでスポットしていて、抜き取りの前後20分に入っていれば True
    if band is None or ent is None:
        return False
    ts = spots().get((band, ent))
    if not ts:
        return False
    for st in x.get('times', ()):
        lo, hi = st - timedelta(minutes=20), st + timedelta(minutes=28)
        if any(lo <= t <= hi for t in ts):
            return True
    return False

def credible(x, band=None, ent=None):
    # DXクラスターのスポットと PSK の受信が同じ時間帯にそろったものは、1局1回でも採る（人の確認と機械の受信が互いを裏付けるため）
    if spotted(x, band, ent):
        x['spot'] = True
        return True
    # 日本の局2局以上、または2つ以上のコールエリアから報告されたものは載せる
    if x['ja'] >= 2 or len(x['areas']) >= 2:
        return True
    # 1局だけの報告：抜き取り3回以上。ローバンドでは、短経路か長経路の半分以上が夜であることも条件にする
    if len(x['s']) < 3:
        return False
    if band in LOW and CTY and ent is not None and ent < len(CTY['ent']):
        e = CTY['ent'][ent]
        return max(dark_frac((e[1], e[2]), x['last']), dark_frac((e[1], e[2]), x['last'], True)) >= 0.5
    return True

# ---- 相手のコールサインと周波数（2026-12-04 追加）
# 今回の抜き取りの live_calls.json（sample_collect.py が data の外に書く）と、前回の now.json に載せた分のうち
# 直近3時間のものを合わせる。コールサインは now.json の hits にだけ置き、data/pskr などの記録には残さない。
# 日本の受信局のコールサインは扱わない（局数だけ）。
def live_calls(t_from):
    out = {}
    prev = load_json(OUT, {})
    for b, v in ((prev.get('recent') or {}).get('bands') or {}).items():
        for h in v.get('hits') or []:
            for c in h.get('calls') or []:
                out.setdefault((b, h.get('e')), {})[c['c']] = c
    cur = load_json(os.path.join(ROOT, 'live_calls.json'), {})
    st = sample_time(cur.get('sid', ''))
    if st and now - st < timedelta(minutes=40):
        for b, cells in (cur.get('cells') or {}).items():
            for dxc, cs in cells.items():
                try:
                    i = adif.get(int(dxc))
                except ValueError:
                    continue
                if i is None:
                    continue
                for c in cs:
                    old = out.setdefault((b, i), {}).get(c['c'])
                    if not old or c['t'] >= old['t'] or c['ja'] > old.get('ja', 0):
                        out[(b, i)][c['c']] = {**c, 'ja': max(c['ja'], (old or {}).get('ja', 0)),
                                               't': max(c['t'], (old or {}).get('t', ''))}
    lim = t_from.strftime('%Y-%m-%dT%H:%MZ')
    return {k: sorted((c for c in d.values() if c.get('t', '') >= lim), key=lambda c: (c['t'], c['ja']), reverse=True)[:3]
            for k, d in out.items()}

# ---- 直近3時間
t_from = now - timedelta(hours=3)
CALLS = live_calls(t_from)
rx, nsamp = read_rx(t_from, now)
recent = {}
for b in BANDS:
    cand = []
    for i, x in rx[b].items():
        if not credible(x, b, i):
            continue
        name, km = ent_info(i)
        if name is None:
            continue
        rs = rarity(i, b)
        cand.append({'e': i, 'name': name, 'km': km, 's': len(x['s']), 'ja': x['ja'],
                     'snr': None if x['snr'] <= -99 else round(x['snr']), 'rare': rs <= RARE_MAX, 'rs': rs,
                     'spot': bool(x.get('spot')), 'f': sorted(x['fields'])[:4],
                     'last': x['last'].strftime('%Y-%m-%dT%H:%MZ'), 'calls': CALLS.get((b, i), [])})
    if not cand:
        continue
    cand.sort(key=lambda c: (not c['rare'], c['rs'] if c['rare'] else 0, -c['km']))
    recent[b] = {'n': len(cand), 'top': [{k: v for k, v in c.items() if k not in ('rs', 'calls')} for c in cand[:TOP]],
                 'all': sorted(c['e'] for c in cand),   # 英語版で、訪れた局の国が受信されていたかを調べるため
                 # 確かな受信のすべて（dx-cluster-watch が、未交信エンティティの受信を知らせるのに使う。2026-12-02 追加）
                 # calls：相手のコールサインと周波数（kHz、信号そのものの周波数）。直近3時間・最大3局（2026-12-04 追加）
                 'hits': [{k: c[k] for k in ('e', 'name', 's', 'ja', 'snr', 'f', 'last', 'spot', 'calls') if k != 'calls' or c[k]}
                          for c in cand]}

# ---- これから3時間の見通し（過去の記録の部分）
h0 = (now.hour + (1 if now.minute >= 30 else 0)) % 24
hours = [(h0 + k) % 24 for k in range(3)]
outlook = {}
if SUM:
    for b in BANDS:
        cand = []
        for k, ed in SUM.get('e', {}).items():
            d = ed.get(b)
            if not d or 'r' not in d:
                continue
            i = int(k)
            if i == JAPAN:
                continue
            rate = max(rdig(d['r'][h]) for h in hours)
            days = max(int(d['wd'][h], 36) if 'wd' in d else 0 for h in hours)
            if rate < OUT_RATE or days < OUT_DAYS:
                continue
            name, km = ent_info(i)
            if name is None:
                continue
            rs = rarity(i, b)
            cand.append({'e': i, 'name': name, 'km': km, 'rate': rate * 10, 'days': days, 'rare': rs <= 24, 'rs': rs})
        if not cand:
            continue
        # 見通しで受信されやすいものは、まれ（合計4以下）にはまずならないので、合計の小さい順（比較的珍しいもの）に並べる
        cand.sort(key=lambda c: (c['rs'], -c['km']))
        outlook[b] = {'n': len(cand), 'top': [{k: v for k, v in c.items() if k not in ('rs', 'rare')} for c in cand[:TOP]]}

# ---- 採点：3時間前までに出した見通しを、その後の3時間の実際の受信と突き合わせる
hist = load_json(HIST, [])
score = load_json(SCORE, {})
keep = []
for h in hist:
    t_issue = datetime.fromisoformat(h['t'])
    if now < t_issue + timedelta(hours=3, minutes=10):
        keep.append(h)
        continue
    act, n_after = read_rx(t_issue, t_issue + timedelta(hours=3))
    if n_after < 5:                      # 抜き取りが少なすぎる窓は採点しない
        continue
    day = t_issue.strftime('%Y-%m-%d')
    sd = score.setdefault(day, {})
    for b in BANDS:
        heard = {i for i, x in act[b].items() if credible(x, b, i)}
        o = h.get('o', {}).get(b, [])
        p = h.get('p', {}).get(b, [])
        if not o and not p:
            continue
        s = sd.setdefault(b, [0, 0, 0, 0])   # [見通しの数, 当たり, 持続の数, 当たり]
        s[0] += len(o); s[1] += sum(1 for i in o if i in heard)
        s[2] += len(p); s[3] += sum(1 for i in p if i in heard)
# 毎時最初の抜き取りで、新しい見通しを記録する
if now.minute < 20:
    keep.append({'t': now.strftime('%Y-%m-%dT%H:%M:%S+00:00'),
                 'o': {b: [c['e'] for c in v['top']] for b, v in outlook.items()},
                 'p': {b: [c['e'] for c in v['top']] for b, v in recent.items()}})
keep = [h for h in keep if datetime.fromisoformat(h['t']) > now - timedelta(days=1)]
cut = (now - timedelta(days=SCORE_DAYS)).strftime('%Y-%m-%d')
score = {d: v for d, v in sorted(score.items()) if d >= cut}

# 直近7日間の採点の合計
week = {}
cut7 = (now - timedelta(days=7)).strftime('%Y-%m-%d')
for d, v in score.items():
    if d < cut7:
        continue
    for b, s in v.items():
        w = week.setdefault(b, [0, 0, 0, 0])
        for k in range(4):
            w[k] += s[k]

# ---- FT8 以外のモードの「いま」（2026-12-28 追加）
MODE_TOP = 12
def _top(cells):
    out = {}
    for band, d in cells.items():
        rows = []
        for i, x in d.items():
            name, km = ent_info(i)
            if name is None:
                continue
            r = {'e': i, 'name': name, 'km': km, 'n': x['n'], 'last': x['last'].strftime('%Y-%m-%dT%H:%MZ')}
            if 'sk' in x:
                r['sk'] = x['sk']
            if x.get('snr') is not None:
                r['snr'] = x['snr']
            rows.append(r)
        if rows:
            rows.sort(key=lambda r: -r['km'])
            out[band] = {'n': len(rows), 'top': rows[:MODE_TOP]}
            if len(rows) > MODE_TOP:   # 上位に入らなかった近い相手の名前（CW ナウキャストの印に使う。2026-12-30 追加）
                out[band]['more'] = [r['name'] for r in rows[MODE_TOP:]]
    return out

def read_rbn(t0, t1):
    """RBN の抜き取り（rbn_collect.py）の記録。向き（tx・rx・bcn）ごとに {band: {cty番号: {n, sk, snr, last}}}"""
    cells = {'tx': {}, 'rx': {}, 'bcn': {}}
    sids = set()
    day = t0.date()
    while day <= t1.date():
        for path in sorted(glob.glob(os.path.join(BASE, 'rbn', f'{day:%Y}', f'{day:%m}', f'{day:%d}', '*.csv.gz'))):
            try:
                with gzip.open(path, 'rt', encoding='utf-8') as f:
                    for r in csv.DictReader(f):
                        st = sample_time(r.get('sample_id', ''))
                        if not st or st < t0 or st >= t1:
                            continue
                        sids.add(r['sample_id'])
                        try:
                            i, n = int(r['dx_ent']), int(r.get('n_reports') or 0)
                        except (TypeError, ValueError):
                            continue
                        if i == JAPAN or r.get('band') not in BANDS:
                            continue
                        k = 'rx' if r.get('dir') == 'RX' else ('bcn' if r.get('kind') in ('NCDXF', 'BEACON') else 'tx')
                        x = cells[k].setdefault(r['band'], {}).setdefault(i, {'n': 0, 'sk': 0, 'snr': None, 'last': st})
                        x['n'] += n
                        try:   # 聞き取った局の数（1回の抜き取りでの最大）
                            x['sk'] = max(x['sk'], int(r.get('n_dx') or 0))
                        except ValueError:
                            pass
                        try:
                            v = float(r.get('snr_p90') or '')
                            x['snr'] = v if x['snr'] is None else max(x['snr'], v)
                        except ValueError:
                            pass
                        if st > x['last']:
                            x['last'] = st
            except OSError:
                continue
        day += timedelta(days=1)
    return cells, len(sids)

def read_spots_mode(t0, t1, mode):
    """DXクラスターの日本の局のスポットのうち、モードが mode のもの。{band: {cty番号: {n, last}}}"""
    out = {}
    for path in sorted(glob.glob(os.path.join(BASE, 'cluster', '*.csv')))[-2:]:
        try:
            with open(path, encoding='utf-8') as f:
                for r in csv.DictReader(f):
                    if (r.get('mode') or '').upper() != mode:
                        continue
                    try:
                        t = datetime.strptime(r['time_utc'], '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
                        i = int(r['ent'])
                    except (KeyError, ValueError):
                        continue
                    if t < t0 or t >= t1 or r.get('band') not in BANDS:
                        continue
                    x = out.setdefault(r['band'], {}).setdefault(i, {'n': 0, 'last': t})
                    x['n'] += 1
                    if t > x['last']:
                        x['last'] = t
        except OSError:
            continue
    return out

rbn_cells, rbn_n = read_rbn(t_from, now + timedelta(minutes=1))
modes = {
    'CW': {'samples': rbn_n, 'since': '2026-12-28', 'tx': _top(rbn_cells['tx']), 'rx': _top(rbn_cells['rx']),
           'bcn': _top(rbn_cells['bcn']), 'spot': _top(read_spots_mode(t_from, now + timedelta(minutes=1), 'CW'))},
    'SSB': {'spot': _top(read_spots_mode(t_from, now + timedelta(minutes=1), 'SSB'))},
}

# ---- 電波で測る 1 ホップの MUF（muf1）
MUF_HIST = os.path.join(SUMDIR, 'muf1_hist.json')
MUF_BANDS = {'40m': 7, '30m': 10, '20m': 14, '17m': 18, '15m': 21, '12m': 24, '10m': 28}
JA_AREA = {'1': (35.7, 139.7), '2': (35.0, 137.0), '3': (34.7, 135.5), '4': (34.4, 132.5), '5': (33.6, 133.5),
           '6': (32.8, 130.7), '7': (39.0, 140.9), '8': (43.1, 141.4), '9': (36.6, 136.6), '0': (37.4, 138.6)}
# 国が広いところは、相手のグリッドの大区画（フィールド）の中心で距離を測る
BIG_ENT = {'China', 'Asiatic Russia', 'European Russia', 'United States', 'Canada', 'Australia', 'Brazil',
           'Kazakhstan', 'India', 'Mongolia', 'Indonesia', 'Argentina'}
HOP = (800, 3500)

def _field_pos(f):
    f = (f or '').strip().upper()
    if len(f) < 2 or not ('A' <= f[0] <= 'R' and 'A' <= f[1] <= 'R'):
        return None
    return ((ord(f[1]) - 65) * 10 - 90 + 5, (ord(f[0]) - 65) * 20 - 180 + 10)

def muf1_scan(t0):
    """t0 以降の抜き取りについて、1 ホップの距離で届いたバンドごとの報告数を数える。{sid: {band: 件数}}"""
    res = {}
    if not CTY:
        return res
    day = t0.date()
    while day <= now.date():
        for path in sorted(glob.glob(os.path.join(BASE, 'pskr', f'{day:%Y}', f'{day:%m}', f'{day:%d}', '*.csv.gz'))):
            name = os.path.basename(path)[:4]
            try:
                ft = datetime(day.year, day.month, day.day, int(name[:2]), int(name[2:]), tzinfo=timezone.utc)
            except ValueError:
                continue
            if ft < t0 - timedelta(minutes=20):
                continue
            with gzip.open(path, 'rt', encoding='utf-8') as f:
                for r in csv.DictReader(f):
                    sid = r.get('sample_id', '')
                    st = sample_time(sid)
                    if not st or st < t0:
                        continue
                    c = res.setdefault(sid, {})
                    if r.get('mode') != 'FT8' or r.get('band') not in MUF_BANDS:
                        continue
                    a = JA_AREA.get((r.get('ja_area') or '').strip())
                    try:
                        i = adif.get(int(r['dx_dxcc']))
                    except (TypeError, ValueError):
                        continue
                    if not a or i is None or i == JAPAN or i >= len(CTY['ent']):
                        continue
                    e = CTY['ent'][i]
                    pos = _field_pos(r.get('dx_field')) if e[0] in BIG_ENT else (e[1], e[2])
                    if not pos:
                        continue
                    if not (HOP[0] <= dist_km(a, pos) <= HOP[1]):
                        continue
                    try:
                        n = int(r.get('n_reports') or 1)
                    except ValueError:
                        n = 1
                    c[r['band']] = c.get(r['band'], 0) + n
        day += timedelta(days=1)
    return res

def muf_of(c):
    ok = [MUF_BANDS[b] for b, n in c.items() if n >= 2]
    return max(ok) if ok else 0

def muf1():
    hist = load_json(MUF_HIST, {})
    if hist:
        last = max(sample_time(k) for k in hist if sample_time(k)) or (now - timedelta(days=29))
        t0 = last - timedelta(minutes=30)
    else:
        t0 = now - timedelta(days=29)          # 初めて動くときだけ、28日分をさかのぼって数える
    for sid, c in muf1_scan(t0).items():
        hist[sid] = [muf_of(c), {b: n for b, n in c.items() if n >= 2}]
    cut = (now - timedelta(days=35)).strftime('%Y%m%d%H%M')
    hist = {k: v for k, v in hist.items() if k >= cut}
    with open(MUF_HIST, 'w', encoding='utf-8') as f:
        json.dump(hist, f, separators=(',', ':'))
    if not hist:
        return None
    # 直近28日間の、日本時間の時間帯ごとの中央値
    c28 = (now - timedelta(days=28)).strftime('%Y%m%d%H%M')
    byh = {}
    for k, v in hist.items():
        if k < c28:
            continue
        h = (sample_time(k).hour + 9) % 24
        byh.setdefault(h, []).append(v[0])
    med = []
    for h in range(24):
        a = sorted(byh.get(h, []))
        med.append(a[len(a) // 2] if len(a) >= 10 else None)
    keys = sorted(hist)
    lk = keys[-1]
    c24 = (now - timedelta(hours=24)).strftime('%Y%m%d%H%M')
    recent = [[k, hist[k][0]] for k in keys if k >= c24]
    # いまの状態：直近1時間（抜き取り3回）の中央値を、この時間帯の普段と比べる（バンドの段で）
    steps = [0, 7, 10, 14, 18, 21, 24, 28]
    last3 = sorted(hist[k][0] for k in keys[-3:])
    cur = last3[len(last3) // 2]
    h = (sample_time(lk).hour + 9) % 24
    state = None
    if med[h] is not None:
        d = steps.index(cur) - steps.index(med[h]) if cur in steps and med[h] in steps else 0
        state = 'high' if d >= 1 else 'low' if d <= -1 else 'normal'
        if med[h] == 28 and cur == 28:
            state = 'normal'                   # 昼は 28MHz で頭打ちになるので、「高い」は判定しない
    return {'sid': lk, 'mhz': hist[lk][0], 'bands': hist[lk][1], 'cur1h': cur, 'state': state,
            'median_hour': med, 'recent': recent, 'hop_km': list(HOP), 'top': 28}

try:
    MUF1 = muf1()
except Exception as e:
    print('muf1 を作れませんでした：', e)
    MUF1 = None

out = {
    'generated': now.strftime('%Y-%m-%d %H:%MZ'),
    'note': '日本の局が受信できた相手（PSK Reporter、20分ごとに8分間の抜き取り）。日本全体の記録で、個々の局で聞こえるとは限らない。',
    'recent': {'from': t_from.strftime('%H:%MZ'), 'to': now.strftime('%H:%MZ'), 'samples': nsamp, 'bands': recent},
    'outlook': {'hours': hours, 'days': SUM.get('days') if SUM else None, 'bands': outlook},
    'score7': week,
    'modes': modes,
    'muf1': MUF1,
}
os.makedirs(SUMDIR, exist_ok=True)
with open(OUT, 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
with open(HIST, 'w', encoding='utf-8') as f:
    json.dump(keep, f, separators=(',', ':'))
with open(SCORE, 'w', encoding='utf-8') as f:
    json.dump(score, f, separators=(',', ':'))
print('1ホップの MUF：', (MUF1 or {}).get('mhz'), 'MHz', (MUF1 or {}).get('state'))
print(f"直近3時間：抜き取り{nsamp}回、{sum(v['n'] for v in recent.values())} エンティティ×バンド。見通し：{len(outlook)}バンド。採点の窓：{len(keep)}")
