# -*- coding: utf-8 -*-
"""
抜き取りのたびに、「その時点で手に入った速報値」を1行だけ記録する（2026-11-29 追加）

spacewx/YYYY-MM.csv は、後から届いた値で埋め直す（確定に近い値になる）。
それとは別に、ナウキャストがその時点で判定に使えた値を残しておく。
物理の判定を、後から「その時点の速報値」と「確定値」の両方で計算し直して比べるため。
この記録は埋め直さず、書き足すだけにする。

保存先：data/inputs/YYYY-MM.csv（取得した時刻の月）
  taken_utc        … 記録した時刻
  sample_id        … 同じ回の抜き取りの名前（報告が届かず抜き取りを記録しなかった回は空欄）
  kp, kp_time      … NOAA の惑星 Kp の最新の値（速報）と、その3時間の始まり
  bz, bt, speed, density, rtsw_time … 太陽風の最新の1分値（L1）と、その時刻
  bz_min30, bz_mean30 … 直近30分の Bz の最小と平均
  proton10, proton_time … GOES の >=10 MeV プロトンの最新の値
  xray, xray_time, xray_max60 … GOES の 0.1-0.8nm X線の最新の値と、直近60分の最大
  f107, f107_time  … 10.7cm 太陽電波（NOAA の30日分の表の最新の値）
  r_scale, s_scale, g_scale … NOAA の宇宙天気スケール（いま）
  fof2, hf, hf2, spread_f, iono_time … 国分寺の最新の観測（ja1bbe-iono の iono.json）
  sw_disturbed, sw_g1 … メール配信（sw_alert.py）の状態のうち、判定の結果だけ（配信先の情報は読まない）
取れなかった項目は空欄にする。
"""
import csv, json, os, statistics, urllib.request
from datetime import datetime, timedelta, timezone

os.environ.setdefault('RESEARCH_DIR', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data'))
import pskr_collect as P

SWPC = P.SWPC
EXTRA = {
    'f107': SWPC + '/products/10cm-flux-30-day.json',
    'scales': SWPC + '/products/noaa-scales.json',
    'iono': 'https://raw.githubusercontent.com/ja1bbe/ja1bbe-iono/main/docs/iono.json',
    'state': 'https://raw.githubusercontent.com/ja1bbe/ja1bbe-iono/main/state/sw_state.json',
}
FIELDS = ['taken_utc', 'sample_id', 'kp', 'kp_time', 'bz', 'bt', 'speed', 'density', 'rtsw_time',
          'bz_min30', 'bz_mean30', 'proton10', 'proton_time', 'xray', 'xray_time', 'xray_max60',
          'f107', 'f107_time', 'r_scale', 's_scale', 'g_scale',
          'fof2', 'hf', 'hf2', 'spread_f', 'iono_time', 'sw_disturbed', 'sw_g1']


def _t(x):
    """NOAA の時刻（'2026-11-29 09:00:00.000'、'2026-11-29T09:00:00Z' など）を UTC の datetime に"""
    try:
        s = str(x).replace('T', ' ').replace('Z', '')[:19]
        return datetime.strptime(s, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        try:
            return datetime.strptime(str(x)[:16], '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None


def _iso(t):
    return t.strftime('%Y-%m-%d %H:%M') if t else ''


def _series(rows, key, filt=None, active=False):
    """[(時刻, 値)] を古い順に（値の入っていないもの、使われていない観測点の値は除く）"""
    out = []
    for r in P._rows(rows):
        if not isinstance(r, dict):
            continue
        if filt and not filt(r):
            continue
        if active and r.get('active', True) is False:
            continue
        v, t = P._num(r.get(key)), _t(r.get('time_tag'))
        if v is not None and t is not None:
            out.append((t, v))
    out.sort(key=lambda x: x[0])
    return out


def _latest(series):
    return series[-1] if series else (None, None)


def _within(series, minutes):
    if not series:
        return []
    t_end = series[-1][0]
    return [v for t, v in series if t > t_end - timedelta(minutes=minutes)]


def _fmt(v, nd=3):
    if v is None or v == '':
        return ''
    if isinstance(v, bool):
        return '1' if v else '0'
    if isinstance(v, float):
        return f'{v:.{nd}g}' if abs(v) < 1e-3 and v != 0 else str(round(v, nd))
    return str(v)


def _get(url):
    try:
        return P._get(url)
    except Exception as e:
        P.log(f'[速報値] {url} を取得できませんでした: {e}')
        return None


def snapshot(raw, sid=''):
    raw = raw or {}
    row = {k: '' for k in FIELDS}
    now = datetime.now(timezone.utc)
    row['taken_utc'] = now.strftime('%Y-%m-%d %H:%M:%S')
    row['sample_id'] = sid or ''

    kp = _series(raw.get('kp'), 'Kp') or _series(raw.get('kp'), 'kp')
    t, v = _latest(kp)
    row['kp'], row['kp_time'] = _fmt(v), _iso(t)

    mag = raw.get('mag')
    bz = _series(mag, 'bz_gsm', active=True)
    bt = _series(mag, 'bt', active=True)
    t, v = _latest(bz)
    row['bz'], row['rtsw_time'] = _fmt(v, 2), _iso(t)
    row['bt'] = _fmt(_latest(bt)[1], 2)
    w30 = _within(bz, 30)
    if w30:
        row['bz_min30'], row['bz_mean30'] = _fmt(min(w30), 2), _fmt(statistics.mean(w30), 2)
    pl = raw.get('plasma')
    sp = _series(pl, 'proton_speed', active=True) or _series(pl, 'speed', active=True)
    dn = _series(pl, 'proton_density', active=True) or _series(pl, 'density', active=True)
    row['speed'], row['density'] = _fmt(_latest(sp)[1], 1), _fmt(_latest(dn)[1], 2)
    if not row['rtsw_time']:
        row['rtsw_time'] = _iso(_latest(sp)[0])

    pr = _series(raw.get('proton'), 'flux', lambda r: r.get('energy') == '>=10 MeV')
    t, v = _latest(pr)
    row['proton10'], row['proton_time'] = _fmt(v), _iso(t)
    xr = _series(raw.get('xray'), 'flux', lambda r: r.get('energy') == '0.1-0.8nm')
    t, v = _latest(xr)
    row['xray'], row['xray_time'] = _fmt(v), _iso(t)
    w60 = _within(xr, 60)
    row['xray_max60'] = _fmt(max(w60)) if w60 else ''

    f = _get(EXTRA['f107'])
    if f:
        t, v = _latest(_series(f, 'flux'))
        row['f107'], row['f107_time'] = _fmt(v, 1), _iso(t)

    sc = _get(EXTRA['scales'])
    if isinstance(sc, dict) and isinstance(sc.get('0'), dict):
        cur = sc['0']
        for k in ('R', 'S', 'G'):
            x = cur.get(k)
            if isinstance(x, dict):
                row[f'{k.lower()}_scale'] = str(x.get('Scale', '') or '')

    io = _get(EXTRA['iono'])
    if isinstance(io, dict) and io.get('recent'):
        rec = sorted((r for r in io['recent'] if isinstance(r, dict) and r.get('time')), key=lambda r: r['time'])
        if rec:
            r = rec[-1]
            row['fof2'], row['hf'], row['hf2'] = _fmt(r.get('foF2'), 2), _fmt(r.get('hF'), 1), _fmt(r.get('hF2'), 1)
            row['spread_f'] = _fmt(r.get('spreadF')) if r.get('spreadF') is not None else ''
            row['iono_time'] = _iso(_t(r['time']))

    st = _get(EXTRA['state'])
    if isinstance(st, dict):
        for k, col in (('disturbed', 'sw_disturbed'), ('g1', 'sw_g1')):
            if isinstance(st.get(k), bool):
                row[col] = _fmt(st[k])
    return row


def record(raw, sid=''):
    row = snapshot(raw, sid)
    path = os.path.join(P.BASE, 'inputs', row['taken_utc'][:7] + '.csv')
    P._append(path, FIELDS, [row])
    filled = sum(1 for k in FIELDS[2:] if row[k] != '')
    P.log(f'[速報値] {row["taken_utc"]} を記録（{filled}/{len(FIELDS) - 2} 項目）')
    return row


if __name__ == '__main__':          # 単独で試すとき：python inputs_snapshot.py
    record(P.SpaceWx().fetch_once(), '')
