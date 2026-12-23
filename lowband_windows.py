# -*- coding: utf-8 -*-
"""
ローバンド（160m・80m）の遠距離の受信を、日の出・日の入りからの時刻のずれで数え直し、
「グレイラインの窓」と「遠距離の強い受信の日ごとの記録（電離圏ダクトの手がかり）」を
data/summary/lowband.json に書き出す。宇宙天気ナウキャストの ① 電波伝搬の現状 が表示に使う。

数え方
  ・日本の局が 8000km 以上離れた相手を受信した記録の行（抜き取り×モード×日本のコールエリア×相手のグリッド大区画）。
    件数ではなく行の数で数える（summarize.py の d と同じ単位）。
  ・相手の位置は、エンティティの代表位置がその大区画の中にあればそれを、なければ大区画の中心を使う
    （米国・カナダ・ロシアなどの大きな国は大区画の中心になり、日の出の時刻に ±40分ほどの幅が出る）。
  ・日本側はコールエリアの代表地点。
  ・各行について、日本側・相手側それぞれの、いちばん近い日の出・日の入り（太陽の上端が地平線、−0.833°）から
    何分ずれているかを求め、±4時間を20分ごとに数える（windows の hist、24個。先頭が −240〜−220分）。
  ・地域（北米・欧州・南米・アフリカ）とバンドごとに、4つの基準（日本の日の出・日本の日の入り・相手の日の出・
    相手の日の入り）のうち、連続する60分に最も多くの行が集まる基準を選び、その山の最大の20分の 0.7倍以上が
    続く範囲を「窓」（from〜to 分）とする。行が 300 に満たない地域・バンドは出さない。
  ・days の act：その日に 80m・160m で日本の局が海外の局を受信した記録の行（距離を問わない）。運用の多さの目安で、
    週末やコンテストで増減する分を割り戻すのに使う。gin・gout：強い受信の行のうち、グレイラインの窓（その時点の windows）の
    中と外の数。窓の外はさらに、両端の太陽の高さで、日本側が薄明か低い太陽（−18〜+10°、gja）、相手側が薄明（−18〜+3°、gdx）、
    両端とも夜（dk）、相手側が昼（lit）に分ける。両端ともグレイラインでも昼でもない dk を、電離圏ダクトの候補とみなす。
  ・dk2：dk のうち、同じ行に日本の受信局が2局以上いたもの（一つの強い局に左右されない値）。
  ・nae・nae2：北米の早開き。北米の 80m の dk（北米の日の出の窓より前、両端とも夜）があった抜き取りの回数と、
    そのうち日本の受信局が2局以上の行があった回数。抜き取りは20分ごとなので、1回はおよそ20分の開きに当たる。
  ・eul2・afl2：欧州・アフリカの遅開き。日本の日の出の窓より前（日本の深夜）で、両端とも夜のうちに、2局以上の日本の局が
    受信した抜き取りの回数。欧州は強い受信（上位1割の SNR が −5dB 以上）の 80m・160m、アフリカは強い受信がとても少ないので
    強さを問わない 80m・160m。北米（日本の東）は日本側が暗くなるとすぐ両端とも夜になるので早く、欧州・アフリカ（日本の西）は
    相手側が暗くなるまで待つので遅く（日本の深夜に）開く、という同じ現象の東と西の見え方とみて、並べて記録する。
  ・日本側の太陽の高さが +10° を超える（日本が昼の）行は、D層の吸収から考えにくいので、窓・日ごとの記録のどちらにも数えない
    （日ごとの sus に件数だけ残す。海外に置いた受信機を日本のコールで報告している例などが疑われる）。
  ・days：日ごと（UTC）の、遠距離の強い受信（上位1割の SNR が −5dB 以上）の行の数（欧州・北米、80m・160m）と
    その日の抜き取りの回数、NOAA の Kp の最大、Bz の最小（1時間平均の最小）、太陽風の速さの平均。
  ・行の数は運用している局の多さにも左右される。窓は「受信が多かった時間帯」で、電離圏ダクトで届いたかどうかは
    区別できない。

  python lowband_windows.py --days 28
"""
import argparse, csv, glob, gzip, json, math, os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get('RESEARCH_DIR') or os.path.join(ROOT, 'data')
OUT = os.path.join(BASE, 'summary', 'lowband.json')
CTY_URL = 'https://ja1bbe.github.io/ja1bbe-iono/cty.json'

ap = argparse.ArgumentParser()
ap.add_argument('--days', type=int, default=28)
ap.add_argument('--cty', default='')          # 手元の cty.json（試験用）。省略時は公開ページから読む
a = ap.parse_args()

if a.cty:
    ENT = json.load(open(a.cty, encoding='utf-8'))['ent']
else:
    import urllib.request
    with urllib.request.urlopen(CTY_URL, timeout=60) as r:
        ENT = json.load(r)['ent']
ADIF = {int(k): v for k, v in json.load(open(os.path.join(ROOT, 'adif_cty.json'), encoding='utf-8')).items()}

JA = {'0': (37.4, 138.6), '1': (35.7, 139.7), '2': (35.0, 137.0), '3': (34.7, 135.5), '4': (34.5, 133.0),
      '5': (33.8, 133.2), '6': (32.0, 130.5), '7': (38.9, 140.8), '8': (43.1, 141.8), '9': (36.6, 136.7)}
R = math.pi / 180
RE = 6371.0
BIN, SPAN = 20, 240
NB = 2 * SPAN // BIN

def dist(p, q):
    c = math.sin(p[0]*R)*math.sin(q[0]*R) + math.cos(p[0]*R)*math.cos(q[0]*R)*math.cos((q[1]-p[1])*R)
    return RE * math.acos(max(-1.0, min(1.0, c)))

def sun_ev(lat, lon, day):
    """日の出・日の入り（UTC）。NOAA の簡易式、太陽の上端が地平線（−0.833°）。白夜・極夜は None。"""
    out = {}
    n = day.timetuple().tm_yday
    for kind in ('rise', 'set'):
        t = 12.0 - lon / 15.0
        for _ in range(3):
            g = 2*math.pi/365*(n - 1 + (t - 12)/24)
            eot = 229.18*(0.000075 + 0.001868*math.cos(g) - 0.032077*math.sin(g) - 0.014615*math.cos(2*g) - 0.040849*math.sin(2*g))
            dec = (0.006918 - 0.399912*math.cos(g) + 0.070257*math.sin(g) - 0.006758*math.cos(2*g)
                   + 0.000907*math.sin(2*g) - 0.002697*math.cos(3*g) + 0.00148*math.sin(3*g))
            c = (math.cos(90.833*R) - math.sin(lat*R)*math.sin(dec)) / (math.cos(lat*R)*math.cos(dec))
            if not -1 <= c <= 1:
                t = None
                break
            ha = math.acos(c) / R
            t = (720 - 4*(lon + (ha if kind == 'rise' else -ha)) - eot) / 60
        if t is not None:
            out[kind] = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(hours=t)
    return out

_cache = {}
def offset(lat, lon, t, kind):
    best = None
    for dd in (-1, 0, 1):
        day = (t + timedelta(days=dd)).date()
        k = (round(lat, 1), round(lon, 1), day)
        if k not in _cache:
            _cache[k] = sun_ev(lat, lon, day)
        e = _cache[k].get(kind)
        if e is not None:
            m = (t - e).total_seconds() / 60
            if best is None or abs(m) < abs(best):
                best = m
    return best

def sun_elev(lat, lon, t):
    """太陽の高度（度）。NOAA の簡易式"""
    doy = t.timetuple().tm_yday
    hr = t.hour + t.minute / 60
    g = 2*math.pi/365*(doy - 1 + (hr - 12)/24)
    eot = 229.18*(0.000075 + 0.001868*math.cos(g) - 0.032077*math.sin(g) - 0.014615*math.cos(2*g) - 0.040849*math.sin(2*g))
    dec = (0.006918 - 0.399912*math.cos(g) + 0.070257*math.sin(g) - 0.006758*math.cos(2*g)
           + 0.000907*math.sin(2*g) - 0.002697*math.cos(3*g) + 0.00148*math.sin(3*g))
    ha = ((hr*60 + eot + 4*lon)/4 - 180) * R
    return math.asin(math.sin(lat*R)*math.sin(dec) + math.cos(lat*R)*math.cos(dec)*math.cos(ha)) / R

TW_LO, TW_HI = -18.0, 3.0      # 薄明（グレイライン）とみなす太陽の高度。伝搬レーダの重ね描きと同じ
JA_DAY = 10.0                   # 日本側の太陽がこれより高い行は数えない（日の出直後・日の入り前の低い太陽までは数える）

def region(la, lo):
    if lo < -30:
        return 'na' if la > 10 else 'sa'
    if lo < 60:
        return 'eu' if la > 30 else 'af'
    return None

now = datetime.now(timezone.utc)
# 日ごとの記録が途中の日にならないよう、UTC の日の始まりにそろえる
since = (now - timedelta(days=a.days)).strftime('%Y%m%d') + '0000'

H = defaultdict(lambda: [0] * NB)            # (band, reg, ref) → 20分ごとの行数
N = Counter()                                 # (band, reg) → 行数
DAY = defaultdict(Counter)                    # date → 'eu80' などの強い受信の行数
SAMPLES = defaultdict(set)                    # date → 抜き取りの id
SUS = Counter()                               # date → 日本側が昼（太陽高度 +10°超）なのに受信した行（物理的に考えにくいので除く）
ACT = Counter()                               # date → 80m・160m で日本の局が海外の局を受信した記録の行（距離を問わない。運用の多さの目安）
AFROWS = []                                   # アフリカの受信の行（強さを問わない）：(date, {基準: ずれ}, 日本側の太陽高度, 相手側の太陽高度, 抜き取り, 日本の受信局の数)
STRONG = []                                   # 強い受信の行：(date, band, reg, {基準: ずれ})
REFS = {'ja_rise': ('ja', 'rise'), 'ja_set': ('ja', 'set'), 'dx_rise': ('dx', 'rise'), 'dx_set': ('dx', 'set')}

for path in sorted(glob.glob(os.path.join(BASE, 'pskr', '*', '*', '*', '????.csv.gz'))):
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as f:
        for r in csv.DictReader(f):
            sid = r['sample_id']
            if sid < since:
                break
            t = datetime.strptime(sid, '%Y%m%d%H%M').replace(tzinfo=timezone.utc) + timedelta(minutes=4)
            SAMPLES[t.strftime('%Y-%m-%d')].add(sid)
            if r['dir'] != 'RX' or r['band'] not in ('160m', '80m'):
                continue
            ACT[t.strftime('%Y-%m-%d')] += 1
            fld = (r['dx_field'] or '').upper()
            if len(fld) != 2 or not fld.isalpha():
                continue
            la0, lo0 = (ord(fld[1]) - 65)*10 - 90, (ord(fld[0]) - 65)*20 - 180
            dx = (la0 + 5, lo0 + 10)
            try:
                e = ENT[ADIF[int(float(r['dx_dxcc']))]]
                if la0 <= e[1] < la0 + 10 and lo0 <= e[2] < lo0 + 20:
                    dx = (e[1], e[2])
            except (ValueError, KeyError, IndexError, TypeError):
                pass
            ja = JA.get(r['ja_area'], JA['1'])
            if dist(ja, dx) < 8000:
                continue
            reg = region(*dx)
            if reg is None:
                continue
            ej = sun_elev(ja[0], ja[1], t)
            if ej > JA_DAY:
                # 160m・80m で 8000km 以上を、日本側が昼のうちに受信したという記録。D層の吸収から考えにくく、
                # 海外に置いた受信機を日本のコールで報告している例などが疑われるので、数えない（日ごとの sus に件数だけ残す）
                SUS[t.strftime('%Y-%m-%d')] += 1
                continue
            band = r['band']
            N[(band, reg)] += 1
            pos = {'ja': ja, 'dx': dx}
            offs = {}
            for ref, (end, kind) in REFS.items():
                m = offset(*pos[end], t, kind)
                offs[ref] = m
                if m is not None and -SPAN <= m < SPAN:
                    H[(band, reg, ref)][int((m + SPAN) // BIN)] += 1
            try:
                strong = float(r['snr_p90']) >= -5
            except (KeyError, TypeError, ValueError):
                strong = False
            if strong and reg in ('eu', 'na'):
                DAY[t.strftime('%Y-%m-%d')][reg + band[:-1]] += 1
                try:
                    nja = int(float(r['n_ja']))
                except (KeyError, TypeError, ValueError):
                    nja = 1
                STRONG.append((t.strftime('%Y-%m-%d'), band, reg, offs, ej, sun_elev(dx[0], dx[1], t), sid, nja))
            if reg == 'af':
                # アフリカは強い受信がとても少ないので、強さを問わずに残す（遅開きの数え方に使う）
                try:
                    nja = int(float(r['n_ja']))
                except (KeyError, TypeError, ValueError):
                    nja = 1
                AFROWS.append((t.strftime('%Y-%m-%d'), offs, ej, sun_elev(dx[0], dx[1], t), sid, nja))

windows = []
for (band, reg), n in sorted(N.items()):
    if n < 300:
        continue
    best = None
    for ref in REFS:
        h = H[(band, reg, ref)]
        s = max(sum(h[i:i+3]) for i in range(NB - 2))
        if best is None or s > best[0]:
            best = (s, ref)
    ref = best[1]
    h = H[(band, reg, ref)]
    p = max(range(NB), key=lambda i: h[i])
    lo = hi = p
    while lo > 0 and h[lo - 1] >= 0.7 * h[p]:
        lo -= 1
    while hi < NB - 1 and h[hi + 1] >= 0.7 * h[p]:
        hi += 1
    windows.append({'band': band, 'reg': reg, 'ref': ref, 'n': n,
                    'from': lo*BIN - SPAN, 'to': (hi + 1)*BIN - SPAN, 'peak': p*BIN - SPAN,
                    'share': round(sum(h[lo:hi+1]) / n, 3), 'hist': h})

# 強い受信を、グレイラインの窓の中と外に分ける（窓はこの集計で求めたもの。窓のない地域・バンドは「外」）
WIN = {(w['band'], w['reg']): w for w in windows}
INOUT = defaultdict(Counter)
EARLY = defaultdict(lambda: (set(), set()))   # date → (北米の早開きがあった抜き取り, うち日本の受信局が2局以上)
LATE = defaultdict(lambda: (set(), set()))    # date → (欧州の遅開きの抜き取り（強い受信・2局以上）, アフリカの遅開きの抜き取り（強さを問わず・2局以上）)
for d, band, reg, offs, ej, ed, sid, nja in STRONG:
    w = WIN.get((band, reg))
    m = offs.get(w['ref']) if w else None
    if m is not None and w['from'] <= m < w['to']:
        INOUT[d]['gin'] += 1
        continue
    INOUT[d]['gout'] += 1
    # 窓の外を、両端の太陽の高さで分ける：日本側が薄明（gja）、相手側が薄明（gdx）、両端とも夜（dk）、相手側が昼（lit）
    if ej >= TW_LO:                  # 日本側が薄明か、日の出直後・日の入り前の低い太陽（+10° まで）
        INOUT[d]['gja'] += 1
    elif TW_LO <= ed <= TW_HI:
        INOUT[d]['gdx'] += 1
    elif ej < TW_LO and ed < TW_LO:
        INOUT[d]['dk'] += 1
        if nja >= 2:
            INOUT[d]['dk2'] += 1
        if reg == 'eu' and nja >= 2:
            # 欧州の遅開き：日本の日の出の窓より前（日本の深夜）、両端とも夜のうちに、欧州の 80m・160m が強く受信された抜き取り
            LATE[d][0].add(sid)
        if reg == 'na' and band == '80m':
            # 北米の早開き：北米の日の出の窓より前（両端とも夜）に、北米の 80m が強く受信された抜き取り
            EARLY[d][0].add(sid)
            if nja >= 2:
                EARLY[d][1].add(sid)
    else:
        INOUT[d]['lit'] += 1

# アフリカの遅開き：日本の日の出の窓（アフリカの 80m の窓を 160m にも使う）より前で、両端とも夜、2局以上が受信した抜き取り
WAF = WIN.get(('80m', 'af'))
for d, offs, ej, ed, sid, nja in AFROWS:
    if nja < 2 or not (ej < TW_LO and ed < TW_LO):
        continue
    m = offs.get(WAF['ref']) if WAF else None
    if m is not None and WAF['from'] <= m < WAF['to']:
        continue
    LATE[d][1].add(sid)

# 宇宙天気（NOAA の1時間値）
SW = defaultdict(lambda: {'kp': [], 'bz': [], 'v': []})
for path in glob.glob(os.path.join(BASE, 'spacewx', '*.csv')):
    with open(path, newline='', encoding='utf-8') as f:
        for r in csv.DictReader(f):
            d = r['hour_utc'][:10]
            for k, col in (('kp', 'kp'), ('bz', 'bz_min'), ('v', 'speed_mean')):
                try:
                    SW[d][k].append(float(r[col]))
                except (KeyError, TypeError, ValueError):
                    pass
days = []
for d in sorted(SAMPLES):
    if d >= now.strftime('%Y-%m-%d'):
        continue                                    # 途中の日は出さない
    w = SW.get(d, {'kp': [], 'bz': [], 'v': []})
    c = DAY.get(d, {})
    io = INOUT.get(d, {})
    days.append({'d': d, 's': len(SAMPLES[d]), 'act': ACT.get(d, 0), 'gin': io.get('gin', 0), 'gout': io.get('gout', 0),
                 'gja': io.get('gja', 0), 'gdx': io.get('gdx', 0), 'dk': io.get('dk', 0), 'lit': io.get('lit', 0),
                 'dk2': io.get('dk2', 0), 'nae': len(EARLY[d][0]) if d in EARLY else 0, 'nae2': len(EARLY[d][1]) if d in EARLY else 0,
                 'eul2': len(LATE[d][0]) if d in LATE else 0, 'afl2': len(LATE[d][1]) if d in LATE else 0,
                 'sus': SUS.get(d, 0),
                 'eu80': c.get('eu80', 0), 'na80': c.get('na80', 0),
                 'eu160': c.get('eu160', 0), 'na160': c.get('na160', 0),
                 'kp': round(max(w['kp']), 2) if w['kp'] else None,
                 'bz': round(min(w['bz']), 1) if w['bz'] else None,
                 'v': round(sum(w['v']) / len(w['v'])) if w['v'] else None})

out = {'generated': now.strftime('%Y-%m-%d %H:%MZ'), 'days_back': a.days,
       'since': (now - timedelta(days=a.days)).strftime('%Y-%m-%d'),
       'bin': BIN, 'span': SPAN, 'windows': windows, 'days': days,
       'counts': {f'{band} {reg}': n for (band, reg), n in sorted(N.items())}}   # 窓を出さなかった地域・バンドも、行の数だけ示す
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
print(f'windows {len(windows)}, days {len(days)} → {OUT}')
for w in windows:
    print(w['band'], w['reg'], w['ref'], w['from'], w['to'], 'peak', w['peak'], 'n', w['n'], 'share', w['share'])
