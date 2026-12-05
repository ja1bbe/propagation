# -*- coding: utf-8 -*-
"""
GitHub Actions 用の「抜き取り」収集（予備実験）  第2版 2026-11-06

毎時1回起動し、PSK Reporter の配信を --minutes 分だけ受け取って集計し、
宇宙天気（NOAA SWPC）の終わった時の値とあわせて data/ に保存する。

第2版の変更点（第1版のデータはそのまま残す）
  ・1回の抜き取りを1つの単位として保存する。報告時刻で時間別に振り分けないので、
    抜き取りが時の境目をまたいでも、件数が2つの時間に分かれたり、
    遅れて届いた報告が捨てられたりしない。
  ・受け取った時間（最初の報告が届いてから止めるまでの秒数）を記録し、
    「1分あたりの報告数」にそろえられるようにする。
  ・どの時のデータとして扱うかは、抜き取りの中央の時刻（UTC）で決める。
    同じ時に2回抜き取った場合も、別々の行として残る。

保存先（data の下）
  pskr/YYYY/MM/DD/HHMM.csv.gz     … 抜き取り1回分の集計（HHMM は開始時刻。第1版は HH.csv.gz）
  pskr_rx/YYYY/MM/DD/HHMM.csv.gz  … 同じ抜き取りでの、バンドごとの日本の受信局の数
  samples_v2.csv                  … 抜き取りの開始・中央・終了時刻、受け取った秒数、報告数
  spacewx/YYYY-MM.csv             … 宇宙天気（第1版と同じ。後から届いた値で埋め直す）
  inputs/YYYY-MM.csv              … その時点で手に入った速報値（埋め直さない。inputs_snapshot.py）
  own/YYYY-MM.csv                 … JA1BBE の電波を海外の局が受信した報告（届く強さの見込みの確かめ用。2026-12-05 追加）
                                     受信局のコールサインは残さず、グリッドの4文字・エンティティ・SNR だけ
  （data の外）live_calls.json     … 今回の抜き取りで日本の局が受信した相手のコールサインと周波数。
                                     git には入れず、続く make_now.py が now.json に直近3時間分だけ載せる

  python sample_collect.py --minutes 8
"""
import argparse, json, os, statistics, threading, time
from collections import defaultdict
from datetime import datetime, timezone

os.environ.setdefault('RESEARCH_DIR', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data'))
import pskr_collect as P

SAMPLE_FIELDS = ['sample_id', 'hour_utc', 'dir', 'band', 'mode', 'ja_area', 'dx_dxcc', 'dx_field',
                 'n_reports', 'n_dx', 'n_ja', 'snr_med', 'snr_p90']
SAMPLE_RX_FIELDS = ['sample_id', 'hour_utc', 'band', 'n_ja_rx']
OWN_FIELDS = ['sample_id', 'time_utc', 'call', 'tx_grid', 'band', 'mode', 'khz', 'rx_dxcc', 'rx_grid4', 'snr']
OWN_CALLS = {c.strip().upper() for c in os.environ.get('OWN_CALLS', 'JA1BBE').split(',') if c.strip()}
LOG_FIELDS = ['sample_id', 'hour_utc', 'start_utc', 'mid_utc', 'end_utc', 'listen_seconds',
              'reports', 'report_t_min_utc', 'report_t_max_utc', 'version']
VERSION = 2


def utc(ts, fmt='%Y-%m-%d %H:%M:%S'):
    return datetime.fromtimestamp(ts, timezone.utc).strftime(fmt)


class SampleAgg:
    """抜き取り1回分をまとめて数える（報告時刻による時間の振り分けはしない）"""

    def __init__(self):
        self.lock = threading.Lock()
        self.cells = defaultdict(lambda: {'n': 0, 'dx': set(), 'ja': set(), 'snr': []})
        self.rx_ja = defaultdict(set)
        self.total = 0
        self.first_arrival = None        # 最初の報告が届いた時刻（受け取りの開始とみなす）
        self.t_min = self.t_max = None   # 報告に付いている時刻の範囲（確認用）
        self.closed = False
        # 日本の局が受信した相手（DX 側）のコールサインと周波数。data には保存せず、make_now.py が now.json に
        # 直近3時間分だけ載せる（2026-12-04 追加）。日本の受信局は数だけで、コールサインはどこにも書かない
        self.calls = defaultdict(dict)   # (band, dxcc) -> {DXコール: {'hz', 'ja': set, 't'}}
        self.own = []                    # JA1BBE の電波を海外の局が受信した報告（受信局のコールサインは持たない）

    def add(self, m):
        now = time.time()
        try:
            t = int(m.get('t') or now)
            band = (m.get('b') or '').lower()
            mode = (m.get('md') or '').upper()
            sa, ra = str(m.get('sa', '')), str(m.get('ra', ''))
            if ra == P.JAPAN and sa != P.JAPAN:
                d, ja, dx, dxc, dxl = 'RX', m.get('rc'), m.get('sc'), sa, m.get('sl')
            elif sa == P.JAPAN and ra != P.JAPAN:
                d, ja, dx, dxc, dxl = 'TX', m.get('sc'), m.get('rc'), ra, m.get('rl')
            else:
                return                                   # 国内どうしは対象外
            snr = m.get('rp')
        except (TypeError, ValueError):
            return
        with self.lock:
            if self.closed:
                return                                   # 止めた後に届いた報告は数えない
            if self.first_arrival is None:
                self.first_arrival = now
            self.t_min = t if self.t_min is None else min(self.t_min, t)
            self.t_max = t if self.t_max is None else max(self.t_max, t)
            c = self.cells[(d, band, mode, P.ja_area(ja), dxc, (dxl or '')[:2].upper())]
            c['n'] += 1
            c['dx'].add((dx or '').upper())
            c['ja'].add((ja or '').upper())
            if isinstance(snr, (int, float)):
                c['snr'].append(snr)
            if d == 'TX' and set((ja or '').upper().split('/')) & OWN_CALLS:
                try:
                    khz = round(int(m.get('f')) / 1000, 3)
                except (TypeError, ValueError):
                    khz = ''
                self.own.append({'time_utc': utc(t), 'call': (ja or '').upper(), 'tx_grid': (m.get('sl') or '').upper()[:6],
                                 'band': band, 'mode': mode, 'khz': khz, 'rx_dxcc': dxc,
                                 'rx_grid4': (dxl or '').upper()[:4], 'snr': snr if isinstance(snr, (int, float)) else ''})
            if d == 'RX':
                self.rx_ja[band].add((ja or '').upper())
                call = (dx or '').strip().upper()
                if call and dxc:
                    k = self.calls[(band, dxc)].setdefault(call, {'hz': None, 'ja': set(), 't': t})
                    k['ja'].add((ja or '').upper())
                    k['t'] = max(k['t'], t)
                    try:
                        k['hz'] = int(m.get('f')) or k['hz']
                    except (TypeError, ValueError):
                        pass
            self.total += 1

    def close(self):
        with self.lock:
            self.closed = True


ap = argparse.ArgumentParser()
ap.add_argument('--minutes', type=float, default=8, help='受け取る時間（最初の報告が届いてから数える）')
ap.add_argument('--wait', type=float, default=3, help='接続して最初の報告が届くまで待つ上限（分）')
a = ap.parse_args()

stop = threading.Event()
agg = SampleAgg()
t_launch = time.time()
th = threading.Thread(target=P.run_mqtt, args=(agg, stop), daemon=True)
th.start()

# 最初の報告が届くまで待つ（接続にかかる時間を受け取り時間に含めないため）
deadline = t_launch + a.wait * 60
while agg.first_arrival is None and time.time() < deadline and not stop.is_set():
    time.sleep(0.5)

if agg.first_arrival is None:
    stop.set()
    th.join(timeout=15)
    P.log(f'{a.wait:g}分待っても報告が届かなかったので、今回の抜き取りは記録しません')
else:
    t_start = agg.first_arrival
    stop.wait(max(0, t_start + a.minutes * 60 - time.time()))
    agg.close()
    t_end = time.time()
    stop.set()
    th.join(timeout=15)

    t_mid = (t_start + t_end) / 2
    sid = utc(t_start, '%Y%m%d%H%M')                 # 抜き取りの名前（開始時刻）
    hour = utc(t_mid, '%Y-%m-%d %H:00')              # どの時として扱うか（中央の時刻）
    y, mo, dd, hm = utc(t_start, '%Y'), utc(t_start, '%m'), utc(t_start, '%d'), utc(t_start, '%H%M')

    rows = []
    for (d, band, mode, area, dxc, dxf), c in agg.cells.items():
        s = sorted(c['snr'])
        rows.append({'sample_id': sid, 'hour_utc': hour, 'dir': d, 'band': band, 'mode': mode,
                     'ja_area': area, 'dx_dxcc': dxc, 'dx_field': dxf, 'n_reports': c['n'],
                     'n_dx': len(c['dx']), 'n_ja': len(c['ja']),
                     'snr_med': statistics.median(s) if s else '',
                     'snr_p90': s[int(0.9 * (len(s) - 1))] if s else ''})
    P._append_gz(os.path.join(P.BASE, 'pskr', y, mo, dd, f'{hm}.csv.gz'), SAMPLE_FIELDS, rows)
    P._append_gz(os.path.join(P.BASE, 'pskr_rx', y, mo, dd, f'{hm}.csv.gz'), SAMPLE_RX_FIELDS,
                 [{'sample_id': sid, 'hour_utc': hour, 'band': b, 'n_ja_rx': len(v)}
                  for b, v in agg.rx_ja.items()])

    if agg.own:   # JA1BBE の電波の受信報告（月ごとの表に書き足す）
        P._append(os.path.join(P.BASE, 'own', f'{y}-{mo}.csv'), OWN_FIELDS, [{'sample_id': sid, **r} for r in agg.own])

    # 相手のコールサインと周波数（data の外に書く。git には入れず、続く make_now.py だけが読む）
    live = {'sid': sid, 'cells': {}}
    for (band, dxc), cs in agg.calls.items():
        top = sorted(cs.items(), key=lambda kv: (-len(kv[1]['ja']), -kv[1]['t']))[:5]
        live['cells'].setdefault(band, {})[str(dxc)] = [
            {'c': c, 'khz': round(v['hz'] / 1000, 1) if v['hz'] else None, 'ja': len(v['ja']),
             't': utc(v['t'], '%Y-%m-%dT%H:%MZ')} for c, v in top]
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'live_calls.json'), 'w', encoding='utf-8') as f:
        json.dump(live, f, ensure_ascii=False)

    sec = round(t_end - t_start)
    P._append(os.path.join(P.BASE, 'samples_v2.csv'), LOG_FIELDS,
              [{'sample_id': sid, 'hour_utc': hour, 'start_utc': utc(t_start), 'mid_utc': utc(t_mid),
                'end_utc': utc(t_end), 'listen_seconds': sec, 'reports': agg.total,
                'report_t_min_utc': utc(agg.t_min) if agg.t_min else '',
                'report_t_max_utc': utc(agg.t_max) if agg.t_max else '', 'version': VERSION}])
    P.log(f'抜き取り {sid}（{hour} UTC として記録）: {sec}秒、報告 {agg.total}件、{len(rows)}組'
          + (f'、JA1BBE の受信報告 {len(agg.own)}件' if agg.own else ''))

# 宇宙天気（1回だけ取得して、まだ保存していない終わった時を書き足す）
raw = P.SpaceWx().fetch_once()

# その時点で手に入った速報値を1行残す（後から埋め直さない。2026-11-29 追加）
try:
    import inputs_snapshot
    inputs_snapshot.record(raw, sid if agg.first_arrival is not None else '')
except Exception as e:
    P.log(f'[速報値] 記録できませんでした: {e}')
