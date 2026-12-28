# -*- coding: utf-8 -*-
"""
Reverse Beacon Network（RBN）の CW のスポットを「抜き取り」で受け取り、日本の局に関わるものだけを記録する。
2026-12-28 作成。PSK Reporter の抜き取り（sample_collect.py）と同じ時刻に、同じ長さ（既定 8 分）受け取って、
FT8 と CW の「届いた・届かない」を同じ時間で比べられるようにする。

RBN の telnet（telnet.reversebeacon.net:7000、CW と RTTY）につなぎ、名乗り（既定 JA1BBE）を送ると、
世界中のスキマー（CW を自動で聞き取る受信局）が聞き取った局のスポットが流れてくる。
  例）DX de EA5WU-#:     7012.0  JA1XXX         CW    12 dB  24 WPM  CQ      1012Z

残すもの（日本の局のコールサインは残さない。コールエリアの数字だけ）
  rbn/YYYY/MM/DD/HHMM.csv.gz  … 抜き取り1回分の集計
      dir      TX＝日本の局の電波を海外のスキマーが聞き取った／RX＝海外の局の電波を日本のスキマーが聞き取った
      band, mode（CW・RTTY）, kind（CQ・DX・BEACON・NCDXF）, ja_area,
      dx_ent（海外側のエンティティ。docs/cty.json の並び順の番号）, dx_field（そのエンティティの代表位置のグリッド2文字。おおよそ）,
      n_reports, n_dx（海外側の局の数）, n_ja（日本側の局の数）, snr_med, snr_p90, wpm_med
  rbn_beacon/YYYY-MM.csv       … 国際ビーコン JA2IGY を海外のスキマーが聞き取った記録（1件ずつ。時刻・バンド・スキマーのエンティティ・SNR）
  own_rbn/YYYY-MM.csv          … JA1BBE（OWN_CALLS）の CW を海外のスキマーが聞き取った記録（1件ずつ。スキマーのコールサインは残さず、エンティティと SNR）
  rbn/skimmers.csv             … 海外のスキマーのコールサインとエンティティ（あとで位置の表を作るため。日本のスキマーは載せない）
  rbn_samples.csv              … 抜き取りの記録（開始・終了・秒数・世界のスポット数・残した数）

スキマーの SNR は FT8 とは測る幅が違う（FT8 は 2500Hz、スキマーはもっと狭い）ので、そのまま比べない。
まずは「届いた・届かない」で比べる。

  python rbn_collect.py --minutes 8
"""
import argparse, csv, gzip, io, os, re, socket, statistics, sys, time
from collections import defaultdict
from datetime import datetime, timezone

import cluster_collect as C   # cty.json の読み込み・エンティティの判定・バンドの判定を共用する

BASE = C.BASE
HOST = os.environ.get('RBN_HOST', 'telnet.reversebeacon.net')
PORT = int(os.environ.get('RBN_PORT', '7000'))
LOGIN = os.environ.get('RBN_LOGIN', 'JA1BBE')
OWN_CALLS = {c.strip().upper() for c in os.environ.get('OWN_CALLS', 'JA1BBE').split(',') if c.strip()}
BEACONS = {'JA2IGY'}
UTC = timezone.utc

SPOT = re.compile(r'^DX de\s+([A-Z0-9/]+?)(?:-\d+)?-#:?\s+(\d+(?:\.\d+)?)\s+([A-Z0-9/]+)\s+(CW|RTTY)\s+(-?\d+)\s*dB\s+(\d+)\s+(?:WPM|BPS)\s+'
                  r'(CQ|DX|BEACON|NCDXF B)?\s*(\d{4})Z')
FIELDS = ['sample_id', 'hour_utc', 'dir', 'band', 'mode', 'kind', 'ja_area', 'dx_ent', 'dx_field',
          'n_reports', 'n_dx', 'n_ja', 'snr_med', 'snr_p90', 'wpm_med']
BEACON_FIELDS = ['sample_id', 'time_utc', 'beacon', 'band', 'khz', 'skimmer_ent', 'snr', 'wpm']
OWN_FIELDS = ['sample_id', 'time_utc', 'call', 'band', 'khz', 'mode', 'kind', 'rx_ent', 'snr', 'wpm']
LOG_FIELDS = ['sample_id', 'hour_utc', 'start_utc', 'end_utc', 'listen_seconds', 'world_spots', 'kept', 'note']


def log(m):
    print(datetime.now(UTC).strftime('%H:%M:%S'), '[RBN]', m, flush=True)


def utc(ts, fmt='%Y-%m-%d %H:%M:%S'):
    return datetime.fromtimestamp(ts, UTC).strftime(fmt)


def grid2(lat, lon):
    """緯度経度 → グリッドの上2文字"""
    try:
        return chr(65 + int((float(lon) + 180) // 20)) + chr(65 + int((float(lat) + 90) // 10))
    except (TypeError, ValueError):
        return ''


def ja_area(call):
    m = re.search(r'\d', (call or '').split('/')[0])
    return m.group(0) if m else ''


def base_call(call):
    parts = [p for p in (call or '').upper().split('/') if p]
    return max(parts, key=len) if parts else ''


def parse(line):
    """スポットの1行 → dict。読めなければ None"""
    m = SPOT.match(line.strip())
    if not m:
        return None
    sk, khz, dx, mode, snr, wpm, kind, hhmm = m.groups()
    return {'skimmer': sk.upper(), 'khz': float(khz), 'dx': dx.upper(), 'mode': mode, 'snr': int(snr), 'wpm': int(wpm),
            'kind': ('NCDXF' if kind == 'NCDXF B' else kind or ''), 'hhmm': hhmm}


class Agg:
    def __init__(self, cty, japan):
        self.cty, self.japan = cty, japan
        self.cells = defaultdict(lambda: {'n': 0, 'dx': set(), 'ja': set(), 'snr': [], 'wpm': []})
        self.beacon, self.own, self.skimmers = [], [], {}
        self.world = self.kept = 0

    def add(self, s, now):
        self.world += 1
        band = C.band_of(s['khz'])
        if not band:
            return
        e_sk, e_dx = self.cty.find(s['skimmer']), self.cty.find(s['dx'])
        if e_sk is None or e_dx is None:
            return
        sk_ja, dx_ja = e_sk == self.japan, e_dx == self.japan
        if sk_ja == dx_ja:
            return                                     # 国内どうし・海外どうしは対象外
        if dx_ja:                                      # 日本の局の電波を、海外のスキマーが聞き取った
            d, ja, dxc, dxe = 'TX', s['dx'], s['skimmer'], e_sk
            self.skimmers[s['skimmer']] = e_sk
        else:                                          # 海外の局の電波を、日本のスキマーが聞き取った
            d, ja, dxc, dxe = 'RX', s['skimmer'], s['dx'], e_dx
        ent = self.cty.ent[dxe] if 0 <= dxe < len(self.cty.ent) else None
        field = grid2(ent[1], ent[2]) if ent else ''
        c = self.cells[(d, band, s['mode'], s['kind'], ja_area(ja), dxe, field)]
        c['n'] += 1
        c['dx'].add(dxc)
        c['ja'].add(ja)
        c['snr'].append(s['snr'])
        c['wpm'].append(s['wpm'])
        self.kept += 1
        t = utc(now)
        if d == 'TX' and base_call(s['dx']) in BEACONS:
            self.beacon.append({'time_utc': t, 'beacon': base_call(s['dx']), 'band': band, 'khz': s['khz'],
                                'skimmer_ent': e_sk, 'snr': s['snr'], 'wpm': s['wpm']})
        if d == 'TX' and set(s['dx'].split('/')) & OWN_CALLS:
            self.own.append({'time_utc': t, 'call': s['dx'], 'band': band, 'khz': s['khz'], 'mode': s['mode'],
                             'kind': s['kind'], 'rx_ent': e_sk, 'snr': s['snr'], 'wpm': s['wpm']})


def listen(agg, minutes, wait_min):
    """telnet につないで名乗り、minutes 分だけスポットを受け取る。(開始, 終了, 説明) を返す"""
    sock = socket.create_connection((HOST, PORT), timeout=30)
    sock.settimeout(5)
    buf = b''
    t0 = time.time()
    while b'call' not in buf.lower() and time.time() - t0 < 30:   # 「Please enter your call:」を待つ
        try:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        except socket.timeout:
            pass
    sock.sendall((LOGIN + '\r\n').encode('ascii'))
    t_start = None
    deadline_first = time.time() + wait_min * 60
    buf = b''
    while True:
        now = time.time()
        if t_start is None and now > deadline_first:
            sock.close()
            return None, now, f'{wait_min:g}分待ってもスポットが届かなかった'
        if t_start is not None and now - t_start >= minutes * 60:
            break
        try:
            chunk = sock.recv(65536)
            if not chunk:
                sock.close()
                return t_start, time.time(), 'RBN 側から切られた'
            buf += chunk
        except socket.timeout:
            continue
        *lines, buf = buf.split(b'\n')
        for ln in lines:
            s = parse(ln.decode('ascii', 'replace'))
            if s:
                if t_start is None:
                    t_start = time.time()
                agg.add(s, time.time())
    try:
        sock.sendall(b'bye\r\n')
    except OSError:
        pass
    sock.close()
    return t_start, time.time(), ''


def append_csv(path, fields, rows, gz=False):
    if not rows:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    if gz:
        with gzip.open(path, 'at', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=fields)
            if new:
                w.writeheader()
            w.writerows(rows)
    else:
        with open(path, 'a', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=fields)
            if new:
                w.writeheader()
            w.writerows(rows)


def save_skimmers(agg, today):
    """海外のスキマーのコールサインとエンティティ（最初と最後に見た日）を更新する"""
    if not agg.skimmers:
        return
    path = os.path.join(BASE, 'rbn', 'skimmers.csv')
    known = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            for r in csv.DictReader(f):
                known[r['skimmer']] = r
    for sk, e in agg.skimmers.items():
        r = known.get(sk) or {'skimmer': sk, 'ent': e, 'first_seen': today}
        r['ent'], r['last_seen'] = e, today
        known[sk] = r
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['skimmer', 'ent', 'first_seen', 'last_seen'])
        w.writeheader()
        w.writerows(sorted(known.values(), key=lambda r: r['skimmer']))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--minutes', type=float, default=8, help='受け取る時間（最初のスポットが届いてから数える）')
    ap.add_argument('--wait', type=float, default=3, help='最初のスポットが届くまで待つ上限（分）')
    a = ap.parse_args()

    import json
    cty = C.Cty(json.loads(C.get(C.CTY_URL)))
    japan = cty.find('JA1AA')
    agg = Agg(cty, japan)
    t_launch = time.time()
    try:
        t_start, t_end, note = listen(agg, a.minutes, a.wait)
    except OSError as e:
        t_start, t_end, note = None, time.time(), f'つなげなかった（{e}）'
    if t_start is None:
        append_csv(os.path.join(BASE, 'rbn_samples.csv'), LOG_FIELDS,
                   [{'sample_id': utc(t_launch, '%Y%m%d%H%M'), 'hour_utc': utc(t_launch, '%Y-%m-%d %H:00'),
                     'start_utc': '', 'end_utc': utc(t_end), 'listen_seconds': 0, 'world_spots': agg.world,
                     'kept': agg.kept, 'note': note}])
        log(f'今回は記録しません：{note}')
        return

    sid = utc(t_start, '%Y%m%d%H%M')
    hour = utc((t_start + t_end) / 2, '%Y-%m-%d %H:00')
    y, mo, dd, hm = utc(t_start, '%Y'), utc(t_start, '%m'), utc(t_start, '%d'), utc(t_start, '%H%M')
    rows = []
    for (d, band, mode, kind, area, dxe, field), c in agg.cells.items():
        s = sorted(c['snr'])
        rows.append({'sample_id': sid, 'hour_utc': hour, 'dir': d, 'band': band, 'mode': mode, 'kind': kind,
                     'ja_area': area, 'dx_ent': dxe, 'dx_field': field, 'n_reports': c['n'],
                     'n_dx': len(c['dx']), 'n_ja': len(c['ja']),
                     'snr_med': statistics.median(s), 'snr_p90': s[int(0.9 * (len(s) - 1))],
                     'wpm_med': statistics.median(c['wpm'])})
    append_csv(os.path.join(BASE, 'rbn', y, mo, dd, f'{hm}.csv.gz'), FIELDS, rows, gz=True)
    append_csv(os.path.join(BASE, 'rbn_beacon', f'{y}-{mo}.csv'), BEACON_FIELDS, [{'sample_id': sid, **r} for r in agg.beacon])
    append_csv(os.path.join(BASE, 'own_rbn', f'{y}-{mo}.csv'), OWN_FIELDS, [{'sample_id': sid, **r} for r in agg.own])
    save_skimmers(agg, utc(t_start, '%Y-%m-%d'))
    sec = round(t_end - t_start)
    append_csv(os.path.join(BASE, 'rbn_samples.csv'), LOG_FIELDS,
               [{'sample_id': sid, 'hour_utc': hour, 'start_utc': utc(t_start), 'end_utc': utc(t_end),
                 'listen_seconds': sec, 'world_spots': agg.world, 'kept': agg.kept, 'note': note}])
    log(f'抜き取り {sid}: {sec}秒、世界のスポット {agg.world}件のうち日本に関わるもの {agg.kept}件、{len(rows)}組'
        + (f'、JA2IGY {len(agg.beacon)}件' if agg.beacon else '') + (f'、JA1BBE {len(agg.own)}件' if agg.own else '')
        + (f'（{note}）' if note else ''))


if __name__ == '__main__':
    try:
        main()
    except Exception as e:     # RBN の収集に失敗しても、ほかの収集は止めない
        log(f'失敗しました（ほかの収集は続けます）：{e}')
        sys.exit(0)
