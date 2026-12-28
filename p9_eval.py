"""P9 の評価（predictions.md の P9：届く強さの見込み 2026-12-05 版と、JA1BBE の電波の実測の比べ合い）。

対象期間のデータを集計する前（2026-12-20 まで）にリポジトリへ入れる、と P9 で決めた評価用のスクリプト。
宇宙天気ナウキャストの 2026-12-05 版（ja1bbe-iono の docs/nowcast.html、コミット 6239371）の lbCalc を
そのまま Python に移した。計算の式は変えない。

使い方:
  python p9_eval.py                       # 対象期間 2026-12-06〜2026-12-27 を評価して表示
  python p9_eval.py --exclude p9_exclude.csv --out p9_result.json
  python p9_eval.py --from 2026-12-05 --to 2026-12-05   # 動作の確認（対象期間の外の日だけで試す）

P9 で決めた条件:
  データ      data/own（JA1BBE の電波を海外の局が受信した PSK Reporter の報告）。送信側のグリッドが PM95RN のものだけ。
  送信        500W、給電線の損失 1.5dB
  アンテナ    160m・80m 2dBi、40m・30m 6dBi、20m〜10m 8.5dBi、6m 11dBi、大地反射の利得 一律 +5dB
  受信側      アンテナ 0dBi、雑音「住宅地」（ITU-R P.372）、帯域 2.5kHz
  SFI         その日の F10.7（data/gfz/kp の f107obs）
  オーロラ帯  計算に入れない
  受信地      グリッド4文字の中心
  ずれ        r ＝ 実測の SNR − 推定 SNR（推定が MUF を超えて「届かない」としたものは別に数え、r から除く）
  判定        報告100件以上、かつ30件以上のバンドが3つ以上。（a）r の中央値が −5〜+10dB、（b）「届かない」に届いた割合 20% 以下

--exclude には、条件（500W・アンテナを上げた状態）と違う運用をした時間を、UTC の「開始,終了」で1行ずつ書く
（例：2026-12-17 10:00,2026-12-17 14:00）。この一覧は結果を見る前に決める（predictions.md の追記を参照）。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics as st
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
HERE = Path(__file__).resolve().parent
R = math.pi / 180
EARTH = 6371.0

# ---------------------------------------------------------------- 2026-12-05 版の定数（nowcast.html から）
LB_F = {'160m': 1.85, '80m': 3.6, '60m': 5.36, '40m': 7.1, '30m': 10.13, '20m': 14.1, '17m': 18.1,
        '15m': 21.1, '12m': 24.93, '10m': 28.1, '6m': 50.2}
LB_ENV = {'quiet': (53.6, 28.6), 'rural': (67.2, 27.7), 'res': (72.5, 27.7), 'city': (76.8, 27.7)}
LB_EXCESS = 10

# ---------------------------------------------------------------- P9 で決めた条件
TX_GRID = 'PM95RN'
POWER_W = 500
FEED_DB = 1.5
ENV = 'res'
GROUND_DB = 5.0
ANT_DBI = {'160m': 2, '80m': 2, '40m': 6, '30m': 6, '20m': 8.5, '17m': 8.5, '15m': 8.5, '12m': 8.5, '10m': 8.5, '6m': 11}
PERIOD = ('2026-12-06', '2026-12-27')


def lb_fa(band: str, env: str = ENV) -> float:
    lf = math.log10(LB_F[band])
    c, d = LB_ENV.get(env, LB_ENV['res'])
    mm, gal = c - d * lf, 52 - 23 * lf
    return 10 * math.log10(10 ** (mm / 10) + 10 ** (gal / 10))


def sun_elev(lat: float, lon: float, t: datetime) -> float:
    """nowcast.html の sunElev と同じ式"""
    doy = (datetime(t.year, t.month, t.day, tzinfo=UTC) - datetime(t.year, 1, 1, tzinfo=UTC)).days + 1
    hr = t.hour + t.minute / 60   # nowcast.html と同じく秒は使わない
    g = 2 * math.pi / 365 * (doy - 1 + (hr - 12) / 24)
    eq = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                   - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    dec = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
           + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    ha = ((hr * 60 + eq + 4 * lon) / 4 - 180) * R
    la = lat * R
    return math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)) / R


def bearing_dist(la1, lo1, la2, lo2):
    p1, p2, dl = la1 * R, la2 * R, (lo2 - lo1) * R
    d = math.acos(min(1, math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)))
    az = (math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)) / R + 360) % 360
    return az, d * EARTH


def dest(la, lo, az, km):
    d, p1, t = km / EARTH, la * R, az * R
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(t))
    l2 = lo * R + math.atan2(math.sin(t) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return p2 / R, ((l2 / R + 540) % 360) - 180


def grid_ll(g: str):
    g = (g or '').strip().upper()
    if len(g) < 4 or not ('A' <= g[0] <= 'R' and 'A' <= g[1] <= 'R' and g[2].isdigit() and g[3].isdigit()):
        return None
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6 and 'A' <= g[4] <= 'X' and 'A' <= g[5] <= 'X':
        lon += (ord(g[4]) - 65) * (2 / 24) + 1 / 24
        lat += (ord(g[5]) - 65) * (1 / 24) + 1 / 48
    else:
        lon += 1
        lat += 0.5
    return lat, lon


def lb_calc(st_lat, st_lon, az, km, t: datetime, band: str, sfi: float, tx_dbi: float) -> dict:
    """nowcast.html（2026-12-05 版）の lbCalc。オーロラ帯の吸収は入れない（aur = null）"""
    f, Re, h = LB_F[band], EARTH, 300
    n = max(1, math.ceil(km / 3500))
    d = km / n
    s = 2 * math.sqrt((Re + h) ** 2 + Re ** 2 - 2 * Re * (Re + h) * math.cos(d / 2 / Re))
    S = n * s
    fsl = 32.45 + 20 * math.log10(f) + 20 * math.log10(S)
    refl = 2 * (n - 1)
    R12 = max(0, (sfi - 67) / 0.97)
    absorb, muf = 0.0, 1e9
    for i in range(n):
        for x in (i * d + min(200, d / 4), (i + 1) * d - min(200, d / 4)):
            la, lo = dest(st_lat, st_lon, az, x)
            chi = 90 - sun_elev(la, lo, t)
            I = (1 + 0.0037 * R12) * max(0, math.cos(0.881 * chi * R)) ** 1.3
            absorb += 0.8 * 677.2 * I / ((f + 1.2) ** 1.98 + 10.2) + 0.15 * (10 / f) ** 2
        la, lo = dest(st_lat, st_lon, az, (i + 0.5) * d)

        def day_at(tt):
            return max(0, min(1, (sun_elev(la, lo, tt) + 6) / 36))
        day = max(day_at(t), 0.7 * day_at(t - timedelta(seconds=5400)), 0.4 * day_at(t - timedelta(seconds=10800)))
        foN, foD = 0.02 * sfi + 2.5, 0.065 * sfi + 2.5
        fo = foN + (foD - foN) * math.sqrt(day)
        muf = min(muf, fo * min(3.2, 1 + 2.2 * d / 3000))
    loss = fsl + refl + absorb + LB_EXCESS
    fa = lb_fa(band)
    snr = 10 * math.log10(POWER_W) - FEED_DB + tx_dbi - loss - (-170 + fa)
    over = False
    if f > muf:
        over = True
        snr = -99
    elif f > 0.9 * muf:
        snr -= 6
    return {'snr': snr, 'muf': muf, 'n': n, 'over': over, 'loss': loss, 'abs': absorb}


# ---------------------------------------------------------------- データ
def load_sfi() -> dict:
    out = {}
    for p in sorted((HERE / 'data' / 'gfz' / 'kp').glob('*.csv')):
        with p.open(encoding='utf-8') as f:
            for r in csv.DictReader(f):
                try:
                    out[r['date']] = float(r['f107obs'])
                except (KeyError, ValueError):
                    pass
    return out


def load_exclude(path: str | None) -> list:
    rng = []
    if not path:
        return rng
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.split('#')[0].strip()
            if not line:
                continue
            a, b = [x.strip() for x in line.split(',')[:2]]
            rng.append((datetime.fromisoformat(a).replace(tzinfo=UTC), datetime.fromisoformat(b).replace(tzinfo=UTC)))
    return rng


def region(lat: float, lon: float) -> str:
    if lat < -10 and 100 <= lon <= 180:
        return 'オセアニア'
    if -170 <= lon <= -50 and lat >= 12:
        return '北米'
    if -90 <= lon <= -30 and lat < 12:
        return '南米'
    if -25 <= lon <= 50 and lat >= 35:
        return '欧州'
    if -20 <= lon <= 55 and lat < 35:
        return 'アフリカ'
    return 'その他'


def summ(v: list) -> dict:
    if not v:
        return {'n': 0}
    q = st.quantiles(v, n=4) if len(v) >= 4 else [min(v), st.median(v), max(v)]
    return {'n': len(v), 'median': round(st.median(v), 1), 'q1': round(q[0], 1), 'q3': round(q[2], 1)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--from', dest='d0', default=PERIOD[0])
    ap.add_argument('--to', dest='d1', default=PERIOD[1])
    ap.add_argument('--exclude', help='条件と違う運用の時間（UTC、「開始,終了」を1行ずつ）')
    ap.add_argument('--out', help='結果を JSON で書き出す')
    a = ap.parse_args()

    st_lat, st_lon = grid_ll(TX_GRID)
    sfi_by_day = load_sfi()
    excl = load_exclude(a.exclude)
    rows, skipped = [], {'送信グリッドが違う': 0, '期間外': 0, '除く時間': 0, 'SFI なし': 0, '受信地・バンド不明': 0, 'SNR なし': 0}
    for p in sorted((HERE / 'data' / 'own').glob('*.csv')):
        with p.open(encoding='utf-8') as f:
            for r in csv.DictReader(f):
                if (r.get('tx_grid') or '').upper() != TX_GRID:
                    skipped['送信グリッドが違う'] += 1
                    continue
                t = datetime.strptime(r['time_utc'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=UTC)
                day = t.date().isoformat()
                if not (a.d0 <= day <= a.d1):
                    skipped['期間外'] += 1
                    continue
                if any(x0 <= t <= x1 for x0, x1 in excl):
                    skipped['除く時間'] += 1
                    continue
                if day not in sfi_by_day:
                    skipped['SFI なし'] += 1
                    continue
                if (r.get('snr') or '').strip() == '':   # SNR の付いていない報告は r が出せないので除く（2026-12-28。数は記録する）
                    skipped['SNR なし'] += 1
                    continue
                ll = grid_ll(r.get('rx_grid4', ''))
                band = r.get('band', '')
                if not ll or band not in LB_F:
                    skipped['受信地・バンド不明'] += 1
                    continue
                az, km = bearing_dist(st_lat, st_lon, ll[0], ll[1])
                c = lb_calc(st_lat, st_lon, az, km, t, band, sfi_by_day[day], ANT_DBI[band] + GROUND_DB)
                rows.append({'t': t, 'band': band, 'snr': float(r['snr']), 'est': c['snr'], 'over': c['over'],
                             'reg': region(*ll), 'km': km})

    ok = [x for x in rows if not x['over']]
    r_all = [x['snr'] - x['est'] for x in ok]
    by_band: dict = {}
    by_reg: dict = {}
    for x in ok:
        by_band.setdefault(x['band'], []).append(x['snr'] - x['est'])
        by_reg.setdefault(x['reg'], []).append(x['snr'] - x['est'])
    n_over = sum(x['over'] for x in rows)
    bands30 = [b for b, v in by_band.items() if len(v) >= 30]
    res = {
        '期間': [a.d0, a.d1], '報告': len(rows), '推定で届かないとした報告': n_over,
        '届かないとした割合': round(n_over / len(rows), 3) if rows else None,
        'r（全体）': summ(r_all),
        'r（バンドごと）': {b: summ(v) for b, v in sorted(by_band.items(), key=lambda kv: LB_F[kv[0]])},
        'r（経路の向きごと）': {k: summ(v) for k, v in by_reg.items()},
        '30件以上のバンド': bands30, '除いた報告': skipped,
    }
    judge = len(rows) >= 100 and len(bands30) >= 3
    if judge:
        m = res['r（全体）'].get('median')
        res['判定（a）r の中央値 −5〜+10dB'] = '当たり' if m is not None and -5 <= m <= 10 else '外れ'
        res['判定（b）届かないとした割合 20% 以下'] = '当たり' if res['届かないとした割合'] <= 0.2 else '外れ'
    else:
        res['判定'] = '判定不能（報告100件以上、かつ30件以上のバンドが3つ以上、を満たさない）'
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
