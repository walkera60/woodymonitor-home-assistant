"""Read-only recorder model. kg/h = base + cold*beta + cold*wind_m_s*gamma.

Long-term statistics are aligned by their UTC start timestamp. Consumption for
hour h is sum(h)-sum(h-1), never max(raw states). Missing hours and resets are
not bridged. Six-hour blocks smooth burner cycles; shutdowns >=12h and their
two-hour edges cannot teach the weather response. No controller writes.
"""
import argparse
import base64
import datetime as dt
import json
import math
import os
import sqlite3
import statistics
import time
from zoneinfo import ZoneInfo

DB = None
MODEL = None
VERSION = 3
TOTAL = None
TEMP = None
WIND = None
WEATHER = None
LEVEL = None
TIME_ZONE = None


def number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def wind_ms(value, unit):
    factors = {'m/s': 1, 'km/h': 1/3.6, 'mph': .44704, 'kn': .514444,
               'knots': .514444, 'ft/s': .3048}
    if unit not in factors:
        raise ValueError('Unsupported wind unit: ' + str(unit))
    return float(value) * factors[unit]


def celsius(value, unit):
    if unit in ('°C', 'C'):
        return float(value)
    if unit in ('°F', 'F'):
        return (float(value)-32)*5/9
    raise ValueError('Unsupported temperature unit: ' + str(unit))


def atomic_json(path, value):
    tmp = path + '.tmp.' + str(os.getpid())
    with open(tmp, 'w') as f:
        json.dump(value, f, allow_nan=False)
    os.replace(tmp, path)


def load_history(db, now, days=60):
    since = int(now//3600)*3600 - days*86400
    data, units = {}, {}
    for eid in (TOTAL, TEMP, WIND):
        meta = db.execute('SELECT id,unit_of_measurement FROM statistics_meta '
                          'WHERE statistic_id=?', (eid,)).fetchone()
        if not meta:
            data[eid] = {}
            continue
        units[eid] = meta[1]
        data[eid] = {int(ts): (number(mean), number(total)) for ts, mean, total
                     in db.execute('SELECT start_ts,mean,sum FROM statistics '
                                   'WHERE metadata_id=? AND start_ts>=? AND start_ts<? '
                                   'ORDER BY start_ts', (meta[0], since-3600, now//3600*3600))}
    if units.get(TOTAL) not in (None, 'kg'):
        raise ValueError('Consumption statistics must be kg')
    hours, consumption, rejected = {}, {}, 0
    for ts, (_, total) in sorted(data[TOTAL].items()):
        if ts < since or total is None:
            continue
        prev = data[TOTAL].get(ts-3600, (None, None))[1]
        if prev is None:
            continue
        used = total-prev
        if not 0 <= used <= 5:  # resets/corrections/implausible feeder rates
            rejected += 1
            continue
        consumption[ts] = used
        t = data[TEMP].get(ts, (None, None))[0]
        w = data[WIND].get(ts, (None, None))[0]
        if t is None or w is None:
            continue
        t, w = celsius(t, units[TEMP]), wind_ms(w, units[WIND])
        if -40 <= t <= 45 and 0 <= w <= 50:
            cold = max(0, 20-t)
            hours[ts] = (used, cold, cold*w, t, w)
    return hours, consumption, rejected, units


def shutdown_hours(consumption):
    excluded, run = set(), []
    def finish():
        if len(run) >= 12:
            excluded.update(range(run[0]-7200, run[-1]+10800, 3600))
    previous = None
    for ts, used in sorted(consumption.items()):
        if previous is not None and ts != previous+3600:
            finish()
            run = []
        if used <= .005:
            run.append(ts)
        else:
            finish()
            run = []
        previous = ts
    finish()
    return excluded


def observations(hours, excluded):
    result = []
    for start in sorted({ts//21600*21600 for ts in hours}):
        stamps = list(range(start, start+21600, 3600))
        if any(ts not in hours or ts in excluded for ts in stamps):
            continue
        block = [hours[ts] for ts in stamps]
        y = statistics.mean(h[0] for h in block)
        if y < .02:
            continue
        result.append((start, y, [1., statistics.mean(h[1] for h in block),
                                 statistics.mean(h[2] for h in block)]))
    return result


def fit(obs):
    # Nonnegative coordinate descent with scale-normalized ridge. Refit the
    # intercept alongside slopes, rather than clipping an unconstrained fit.
    scales = [1.] + [max(.1, statistics.pstdev(o[2][j] for o in obs)) for j in (1, 2)]
    x = [[v/s for v, s in zip(o[2], scales)] for o in obs]
    y = [o[1] for o in obs]
    beta = [statistics.mean(y), 0., 0.]
    penalty = [0., len(obs)*.05, len(obs)*.2]
    predicted = [beta[0]]*len(obs)
    for _ in range(3000):
        change = 0
        for j in range(3):
            new = max(0., sum(a[j]*(b-p+beta[j]*a[j]) for a, b, p in zip(x, y, predicted)) /
                      (sum(a[j]**2 for a in x)+penalty[j]))
            delta = new-beta[j]
            predicted = [p+delta*a[j] for p, a in zip(predicted, x)]
            change = max(change, abs(delta))
            beta[j] = new
        if change < 1e-8:
            break
    return [b/s for b, s in zip(beta, scales)]


def predict(co, features):
    return sum(c*x for c, x in zip(co, features))


def wind_scale(db, hours, now):
    # Forecast wind is exposed-site met.no wind; learn shelter bias from paired
    # observed weather entity vs local station. Do not assume they are equal.
    rows = db.execute('SELECT s.last_updated_ts,a.shared_attrs FROM states s '
                      'JOIN states_meta m ON m.metadata_id=s.metadata_id '
                      'JOIN state_attributes a ON a.attributes_id=s.attributes_id '
                      'WHERE m.entity_id=? AND s.last_updated_ts>? ORDER BY s.last_updated_ts',
                      (WEATHER, now-8*86400)).fetchall()
    accum = {}
    for (start, raw), (end, _) in zip(rows, rows[1:]):
        if end-start > 7200:
            continue
        a = json.loads(raw)
        w = number(a.get('wind_speed'))
        if w is None:
            continue
        try:
            w = wind_ms(w, a.get('wind_speed_unit'))
        except ValueError:
            continue
        while start < end:
            h = int(start//3600)*3600
            stop = min(end, h+3600)
            total, duration = accum.get(h, (0., 0.))
            accum[h] = (total+w*(stop-start), duration+stop-start)
            start = stop
    pairs = [(hours[h][4], total/duration) for h, (total, duration) in accum.items()
             if h in hours and duration >= 2700 and total/duration > .5]
    if len(pairs) < 24:
        return 1., len(pairs)
    return max(.1, min(3., sum(p[0] for p in pairs)/sum(p[1] for p in pairs))), len(pairs)


def train(db, now):
    hours, consumption, rejected, units = load_history(db, now)
    excluded = shutdown_hours(consumption)
    obs = observations(hours, excluded)
    # Fallback is actual recent calendar consumption, including normal off cycles.
    recent = [y for ts, y in consumption.items() if ts >= now-7*86400]
    fallback = statistics.mean(recent)*24 if len(recent) >= 48 else None
    model = dict(version=VERSION, trained_at=now,
                 trained_date=dt.datetime.fromtimestamp(now, ZoneInfo(TIME_ZONE)).date().isoformat(),
                 history_days=round((max(consumption)-min(consumption)+3600)/86400, 2) if consumption else 0,
                 history_hours=len(consumption), samples=len(obs), sample_hours=6,
                 excluded_shutdown_hours=len(excluded.intersection(consumption)), rejected_hours=rejected,
                 fallback_kg_day=fallback, coefficients=None, learned=False,
                 units=units, reason='insufficient_data')
    if hours:
        model['temperature_range'] = [min(h[3] for h in hours.values()), max(h[3] for h in hours.values())]
        model['wind_range_ms'] = [min(h[4] for h in hours.values()), max(h[4] for h in hours.values())]
    scale, count = wind_scale(db, hours, now)
    model.update(wind_forecast_scale=scale, wind_calibration_hours=count)
    if len(obs) < 28 or len({o[0]//86400 for o in obs}) < 7:
        return model
    if statistics.pstdev(o[2][1] for o in obs) < 1:
        model['reason'] = 'insufficient_temperature_variation'
        return model
    split = int(len(obs)*.8)
    co = fit(obs[:split])
    test = obs[split:]
    baseline = statistics.mean(o[1] for o in obs[:split])
    mae = statistics.mean(abs(o[1]-predict(co, o[2])) for o in test)*24
    base_mae = statistics.mean(abs(o[1]-baseline) for o in test)*24
    final = fit(obs)
    reference_rate = statistics.mean(predict(final, o[2]) for o in obs)
    model.update(coefficients=final, validation_samples=len(test),
                 validation_mae_kg_day=round(mae, 3), baseline_mae_kg_day=round(base_mae, 3),
                 learned=mae <= base_mae*1.1+.05,
                 reason='ok' if mae <= base_mae*1.1+.05 else 'validation_failed',
                 weather_reference_kg_hour=max(.02, reference_rate),
                 rate_cap=max(1., min(5., max(o[1] for o in obs)*1.5)))
    return model


def forecast_intervals(payload, now, scale):
    points = []
    for f in payload.get('forecast') or []:
        try:
            stamp = dt.datetime.fromisoformat(f['datetime'].replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                continue
            t = celsius(f['temperature'], payload['temperature_unit'])
            w = wind_ms(f['wind_speed'], payload['wind_unit'])*scale
            if math.isfinite(t) and math.isfinite(w) and -50 <= t <= 50 and 0 <= w <= 60:
                points.append((stamp.timestamp(), t, w))
        except (KeyError, TypeError, ValueError):
            continue
    points = sorted({p[0]: p for p in points}.values())
    if points and now < points[0][0] <= now+3600:
        # HA hourly forecasts normally begin at the NEXT whole hour. Use that
        # nearest prediction for the partial opening hour as well.
        points.insert(0, (now, points[0][1], points[0][2]))
    intervals = []
    for i, (start, t, w) in enumerate(points):
        end = points[i+1][0] if i+1 < len(points) else start+3600
        # Actual forecast spacing, including met.no 1h/6h intervals.
        end = min(end, start+21600)
        begin = max(now, start)
        if end > begin:
            intervals.append((begin, end, t, w))
    # Daily summaries extend the hourly horizon. HA's daily timestamps mark
    # noon; apply each summary to its local calendar day, using (min+max)/2.
    # Clip overlap so hourly and daily consumption are never double-counted.
    covered = intervals[-1][1] if intervals else now
    zone = ZoneInfo(TIME_ZONE)
    for f in sorted(payload.get('daily_forecast') or [], key=lambda x: x.get('datetime', '')):
        try:
            stamp = dt.datetime.fromisoformat(f['datetime'].replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                continue
            day = stamp.astimezone(zone).date()
            start = dt.datetime.combine(day, dt.time(), zone).timestamp()
            end = dt.datetime.combine(day+dt.timedelta(days=1), dt.time(), zone).timestamp()
            t = celsius((float(f['temperature'])+float(f.get('templow', f['temperature'])))/2,
                        payload['temperature_unit'])
            w = wind_ms(f['wind_speed'], payload['wind_unit'])*scale
            begin = max(now, covered, start)
            if end > begin and math.isfinite(t) and math.isfinite(w) and -50 <= t <= 50 and 0 <= w <= 60:
                intervals.append((begin, end, t, w))
                covered = end
        except (KeyError, TypeError, ValueError):
            continue
    return intervals


def recent_consumption_profile(db, now):
    """Smoothed recorder-derived daily use; only adjacent valid hourly deltas count."""
    meta = db.execute('SELECT id FROM statistics_meta WHERE statistic_id=?', (TOTAL,)).fetchone()
    if not meta:
        return {}
    since = int(now // 3600) * 3600 - 28 * 86400
    rows = db.execute('SELECT start_ts,sum FROM statistics WHERE metadata_id=? AND start_ts>=? '
                      'AND start_ts<? ORDER BY start_ts', (meta[0], since - 3600, now // 3600 * 3600)).fetchall()
    deltas = []
    previous_ts, previous_sum = None, None
    for ts, total in rows:
        total = number(total)
        ts = int(ts)
        if previous_ts is not None and ts == previous_ts + 3600 and total is not None and previous_sum is not None:
            used = total - previous_sum
            if 0 <= used <= 5:
                deltas.append((ts, used))
        previous_ts, previous_sum = ts, total
    result = {}
    for days in (7, 28):
        window = [(ts, used) for ts, used in deltas if ts >= now - days * 86400]
        expected = days * 24
        if len(window) >= expected * .75:
            result[str(days)] = round(sum(v for _, v in window) / len(window) * 24, 3)
    if '7' in result and '28' in result:
        # Keep recent movement, but damp single-week spikes against the month.
        weekly = max(result['28'] * .70, min(result['28'] * 1.30, result['7']))
        result['smoothed_kg_day'] = round(.70 * weekly + .30 * result['28'], 3)
    elif '7' in result:
        result['smoothed_kg_day'] = result['7']
    elif '28' in result:
        result['smoothed_kg_day'] = result['28']
    return result


def silo_history(db, now, model, capacity=None):
    capacity = capacity or float(os.environ['PELLET_SILO_CAPACITY_KG'])
    """Record reliable consumption intervals between successive refills.

    Residual stock at each refill is included in the level balance; cumulative
    Woody feeder usage validates that balance where recorder statistics exist.
    """
    level_meta = db.execute('SELECT metadata_id FROM states_meta WHERE entity_id=?',
                            (LEVEL,)).fetchone()
    if not level_meta:
        return
    since = int(now - 180 * 86400)
    rows = db.execute('SELECT state,last_updated_ts FROM states WHERE metadata_id=? AND last_updated_ts>=? '
                      'ORDER BY last_updated_ts', (level_meta[0], since)).fetchall()
    numeric = []
    for state, stamp in rows:
        value = number(state)
        if value is not None and 0 <= value <= capacity * 1.2:
            numeric.append((float(stamp), value))
    fills = {round(float(x.get('timestamp', 0))): x for x in model.get('fill_events', [])}
    previous = None
    for stamp, value in numeric:
        if previous is not None:
            old_stamp, old_value = previous
            increase = value - old_value
            # Quick rises >=3 kg identify small top-ups, unlike the usual 1 kg decline steps.
            if increase >= 3 and stamp - old_stamp <= 2 * 3600:
                fills[round(stamp)] = dict(timestamp=round(stamp),
                    time=dt.datetime.fromtimestamp(stamp, ZoneInfo(TIME_ZONE)).isoformat(),
                    before_kg=round(old_value, 1), level_kg=round(value, 1), added_kg=round(increase, 1),
                    full=value >= capacity * .75)
        previous = (stamp, value)
    ordered_fills = sorted(fills.values(), key=lambda x: x.get('timestamp', 0))
    total_meta = db.execute('SELECT id FROM statistics_meta WHERE statistic_id=?', (TOTAL,)).fetchone()
    stats = []
    if total_meta:
        stats = [(int(t), number(v)) for t, v in db.execute(
            'SELECT start_ts,sum FROM statistics WHERE metadata_id=? AND start_ts>=? ORDER BY start_ts',
            (total_meta[0], since - 86400)) if number(v) is not None]
    def total_at(stamp):
        value = None
        for t, v in stats:
            if t > stamp:
                break
            value = v
        return value
    cycles = {str(c.get('start_timestamp')): c for c in model.get('cycles', [])}
    index = 0
    while index < len(ordered_fills) - 1:
        first = ordered_fills[index]
        start_ts = float(first['timestamp'])
        end_index = index + 1
        while end_index < len(ordered_fills) and (float(ordered_fills[end_index]['timestamp']) - start_ts) / 86400 < .25:
            end_index += 1
        if end_index >= len(ordered_fills):
            break
        next_fill = ordered_fills[end_index]
        end_ts = float(next_fill['timestamp'])
        duration = (end_ts - start_ts) / 86400
        if duration > 180:
            index = end_index
            continue
        topups = ordered_fills[index + 1:end_index]
        additions = sum(float(x.get('added_kg', 0)) for x in topups)
        level_balance = float(first.get('level_kg', 0)) + additions - float(next_fill.get('before_kg', 0))
        index = end_index
        if level_balance <= 0:
            continue
        a, b = total_at(start_ts), total_at(end_ts)
        meter_used = round(b - a, 2) if a is not None and b is not None and b >= a else None
        tolerance = max(10., level_balance * .35)
        if meter_used is not None and abs(meter_used - level_balance) > tolerance:
            reliable, used, source = False, meter_used, 'meter_level_mismatch'
        elif meter_used is not None:
            reliable, used, source = True, meter_used, 'woody_total_and_level_balance'
        else:
            reliable, used, source = True, round(level_balance, 2), 'level_balance'
        key = str(round(start_ts))
        cycles[key] = dict(start_timestamp=round(start_ts), end_timestamp=round(end_ts),
            start=dt.datetime.fromtimestamp(start_ts, ZoneInfo(TIME_ZONE)).isoformat(),
            end=dt.datetime.fromtimestamp(end_ts, ZoneInfo(TIME_ZONE)).isoformat(),
            duration_days=round(duration, 3), start_level_kg=round(float(first.get('level_kg', 0)), 1),
            end_before_refill_kg=round(float(next_fill.get('before_kg', 0)), 1),
            intervening_topups_kg=round(additions, 1), level_balance_kg=round(level_balance, 2),
            meter_used_kg=meter_used, used_kg=used, kg_per_day=round(used / duration, 3),
            source=source, reliable=reliable)
    model['fill_events'] = ordered_fills[-100:]
    model['cycles'] = sorted(cycles.values(), key=lambda x: x.get('start_timestamp', 0))[-50:]
    valid = [c for c in model['cycles'] if c.get('reliable') and number(c.get('kg_per_day'))]
    model['last_fill'] = model['fill_events'][-1] if model['fill_events'] else None
    model['last_reliable_cycle'] = valid[-1] if valid else None
    model['last_complete_cycle'] = model['last_reliable_cycle']
    active = model['last_fill']
    if active and numeric:
        start_ts = float(active['timestamp'])
        current_ts, level = numeric[-1]
        if current_ts > start_ts:
            balance_used = float(active.get('level_kg', 0)) - level
            a, b = total_at(start_ts), total_at(current_ts)
            meter_used = round(b - a, 2) if a is not None and b is not None and b >= a else None
            used = meter_used if meter_used is not None and meter_used > 0 else max(0., balance_used)
            elapsed = (current_ts - start_ts) / 86400
            model['active_cycle'] = dict(start=active.get('time'), elapsed_days=round(elapsed, 3),
                start_level_kg=active.get('level_kg'), current_level_kg=round(level, 1),
                level_balance_kg=round(balance_used, 2), meter_used_kg=meter_used,
                used_kg=round(used, 2), kg_per_day=round(used / elapsed, 3) if elapsed > .25 and used > 0 else None)


def forecast(model, payload, now):
    out = {k: model.get(k) for k in ('samples', 'sample_hours', 'history_days', 'history_hours',
           'excluded_shutdown_hours', 'rejected_hours', 'trained_at', 'trained_date',
           'validation_mae_kg_day', 'baseline_mae_kg_day', 'wind_forecast_scale',
           'wind_calibration_hours', 'temperature_range', 'wind_range_ms')}
    out.update(days=None, status='unavailable', reason=model.get('reason'), updated_at=now,
               remaining_kg=number(payload.get('remaining_kg')),
               historical_base_kg_day=number(model.get('historical_base_kg_day')),
               recent_7d_kg_day=number(model.get('recent_profile', {}).get('7')),
               recent_28d_kg_day=number(model.get('recent_profile', {}).get('28')),
               last_reliable_cycle=model.get('last_reliable_cycle') or model.get('last_complete_cycle'),
               last_complete_cycle=model.get('last_reliable_cycle') or model.get('last_complete_cycle'),
               cycle_basis_kg_day=number((model.get('last_reliable_cycle') or {}).get('kg_per_day')),
               active_cycle=model.get('active_cycle'),
               active_cycle_use_kg=number((model.get('active_cycle') or {}).get('used_kg')),
               active_cycle_rate_kg_day=number((model.get('active_cycle') or {}).get('kg_per_day')),
               last_fill=model.get('last_fill'),
               fill_events=len(model.get('fill_events', [])),
               cycle_count=len(model.get('cycles', [])), complete_cycles=len(model.get('cycles', [])),
               base_kg_hour=round((number(model.get('historical_base_kg_day')) or 0) / 24, 6),
               temp_kg_hour_degree=None, wind_cold_kg_hour_degree_ms=None,
               weather_factor=1.0, daily_kg=None, effective_kg_day=None, near_term_daily_kg=None)
    remaining = out['remaining_kg']
    base = number(model.get('historical_base_kg_day')) or number(model.get('fallback_kg_day'))
    if base is None:
        base = number(os.environ.get('PELLET_INITIAL_BASELINE_KG_DAY'))
    if base is None or base <= .01:
        out.update(days=None, status='unavailable', reason='no_historical_consumption_baseline')
        return out
    out['historical_base_kg_day'] = round(base, 3)
    out['historical_kg_day'] = round(base, 3)
    out['base_kg_hour'] = round(base / 24, 6)
    if remaining is None or remaining < 0:
        out.update(days=0., daily_kg=round(base, 3), status='invalid_level', reason='invalid_or_stale_magazine')
        return out
    if remaining == 0:
        out.update(days=0., daily_kg=0., status='empty', reason='empty')
        return out

    co = model.get('coefficients')
    intervals = forecast_intervals(payload, now, model.get('wind_forecast_scale', 1.))
    updated = number(payload.get('forecast_updated'))
    usable = bool(model.get('learned') and co and updated and 0 <= now-updated < 10800 and intervals)
    if not model.get('learned'):
        weather_reason = 'weather_model_not_learned'
    elif not co:
        weather_reason = 'weather_coefficients_missing'
    elif updated is None:
        weather_reason = 'forecast_timestamp_missing'
    elif now - updated < 0:
        weather_reason = 'forecast_timestamp_in_future'
    elif now - updated >= 10800:
        weather_reason = 'forecast_stale'
    elif not intervals:
        weather_reason = 'forecast_intervals_empty:h' + str(len(payload.get('forecast') or [])) + ':d' + str(len(payload.get('daily_forecast') or [])) + ':wind=' + str(payload.get('wind_unit')) + ':temp=' + str(payload.get('temperature_unit'))
    else:
        weather_reason = 'ok'
    reference = number(model.get('weather_reference_kg_hour'))
    if reference is None or reference <= .02:
        reference = number(co[0]) if co else None
    base_rate = base / 24
    def weather_factor(t, w):
        if not usable or not co or not reference or reference <= 0:
            return 1.0
        t = max(model['temperature_range'][0]-3, min(model['temperature_range'][1]+3, t))
        w = min(w, model['wind_range_ms'][1]*1.5+1)
        cold = max(0, 20-t)
        predicted = max(.02, min(model.get('rate_cap', 5.), predict(co, [1., cold, cold*w])))
        raw = predicted / reference
        # The learned weather model is only a secondary correction to actual use.
        return max(.80, min(1.25, 1. + .5 * (raw - 1.)))

    weather_sum, hours_sum, day_weather_sum, day_hours, depletion, cursor = 0., 0., 0., 0., None, now
    left = remaining
    if usable:
        for start, end, t, w in intervals:
            if start > cursor + 1:
                break
            start = max(start, cursor)
            if end <= start:
                continue
            factor = weather_factor(t, w)
            hours = (end - start) / 3600
            use_rate = base_rate * factor
            if depletion is None and left <= use_rate * hours:
                depletion = (start - now) / 3600 + left / use_rate
            left -= use_rate * hours
            weather_sum += factor * hours
            hours_sum += hours
            first_day_hours = max(0., min(end, now + 86400) - max(start, now)) / 3600
            day_weather_sum += factor * first_day_hours
            day_hours += first_day_hours
            cursor = end
    if not usable or hours_sum < 1:
        factor = 1.0
        day_factor = 1.0
        depletion = remaining / base_rate
        status = 'historical_base'
        forecast_hours = 0
        forecast_points = 0
        extrapolated_days = round(depletion / 24, 1)
    else:
        factor = weather_sum / hours_sum
        tail_factor = weather_factor(*intervals[-1][2:]) if intervals else factor
        if depletion is None:
            depletion = (cursor - now) / 3600 + max(0., left) / (base_rate * tail_factor)
        if day_hours < 24:
            day_weather_sum += tail_factor * (24 - day_hours)
            day_hours = 24
        day_factor = day_weather_sum / day_hours if day_hours else factor
        status = 'historical_weather'
        forecast_hours = round(hours_sum, 1)
        forecast_points = len(intervals)
        extrapolated_days = round(max(0., depletion-hours_sum)/24, 1)
    days = max(0., depletion / 24)
    effective_rate = remaining / days if days > 0 else 0.
    near_term_rate = base * day_factor
    horizon_rate = base * factor
    out.update(days=days, daily_kg=round(effective_rate, 3),
               effective_kg_day=round(effective_rate, 6), near_term_daily_kg=round(near_term_rate, 3),
               forecast_horizon_daily_kg=round(horizon_rate, 3),
               weather_factor=round(factor, 3), temp_kg_hour_degree=co[1] if co else None,
               wind_cold_kg_hour_degree_ms=co[2] if co else None,
               status=status, reason=weather_reason, forecast_hours=forecast_hours,
               extrapolated_days=extrapolated_days, forecast_points=forecast_points,
               expected_empty_at=dt.datetime.fromtimestamp(now + days * 86400,
                   ZoneInfo(TIME_ZONE)).isoformat())
    out['remaining_days'] = round(days, 6)
    return out



def main():
    p = argparse.ArgumentParser()
    p.add_argument('--payload', default='')
    p.add_argument('--train', action='store_true')
    args = p.parse_args()
    global DB, MODEL, TOTAL, TEMP, WIND, WEATHER, LEVEL, TIME_ZONE
    required = {
        'HA_RECORDER_DB': 'database path', 'PELLET_MODEL_PATH': 'model state path',
        'PELLET_TOTAL_ENTITY': 'cumulative feeder entity ID',
        'PELLET_TEMPERATURE_ENTITY': 'temperature entity ID',
        'PELLET_WIND_ENTITY': 'wind entity ID', 'PELLET_WEATHER_ENTITY': 'weather entity ID',
        'PELLET_LEVEL_ENTITY': 'silo level entity ID', 'PELLET_SILO_CAPACITY_KG': 'silo capacity in kg',
        'HA_TIME_ZONE': 'IANA time zone'
    }
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        p.error('Set required environment variables: ' + ', '.join(missing))
    DB = os.environ['HA_RECORDER_DB']
    MODEL = os.environ['PELLET_MODEL_PATH']
    TOTAL = os.environ['PELLET_TOTAL_ENTITY']
    TEMP = os.environ['PELLET_TEMPERATURE_ENTITY']
    WIND = os.environ['PELLET_WIND_ENTITY']
    WEATHER = os.environ['PELLET_WEATHER_ENTITY']
    LEVEL = os.environ['PELLET_LEVEL_ENTITY']
    TIME_ZONE = os.environ['HA_TIME_ZONE']
    now = time.time()
    try:
        try:
            with open(MODEL) as f:
                model = json.load(f)
        except (OSError, ValueError):
            model = {}
        day = dt.datetime.fromtimestamp(now, ZoneInfo(TIME_ZONE)).date().isoformat()
        db = sqlite3.connect('file:'+DB+'?mode=ro', uri=True, timeout=10)
        try:
            previous_model = model
            if args.train or model.get('version') != VERSION or model.get('trained_date') != day:
                model = train(db, now)
                # Retain cycle/fill records across the daily model refit.
                for key in ('fill_events', 'cycles', 'last_fill', 'last_complete_cycle'):
                    if key in previous_model:
                        model[key] = previous_model[key]
            profile = recent_consumption_profile(db, now)
            model['recent_profile'] = profile
            silo_history(db, now, model)
            rolling = number(profile.get('smoothed_kg_day'))
            cycle = model.get('last_reliable_cycle') or {}
            cycle_rate = number(cycle.get('kg_per_day'))
            if cycle_rate is not None and cycle_rate > .01:
                base = .85 * cycle_rate + .15 * (rolling or cycle_rate)
                active = model.get('active_cycle') or {}
                current_rate = number(active.get('kg_per_day'))
                current_used = number(active.get('used_kg')) or 0
                elapsed = number(active.get('elapsed_days')) or 0
                if current_rate is not None and current_used >= 10 and elapsed >= .5:
                    weight = .35 * min(1., current_used / max(30., cycle.get('used_kg', 30.)))
                    base = (1 - weight) * base + weight * current_rate
                model['historical_base_kg_day'] = round(base, 3)
                model['cycle_kg_day'] = cycle_rate
            elif rolling is not None:
                model['historical_base_kg_day'] = rolling
                model['cycle_kg_day'] = None
            elif model.get('fallback_kg_day') is not None:
                model['historical_base_kg_day'] = model['fallback_kg_day']
                model['cycle_kg_day'] = None
        finally:
            db.close()
        atomic_json(MODEL, model)
        payload = json.loads(base64.b64decode(args.payload)) if args.payload else {}
        out = forecast(model, payload, now)
    except Exception as exc:
        out = dict(days=None, status='unavailable', reason=str(exc)[:180], updated_at=now)
    print(json.dumps(out, allow_nan=False))


if __name__ == '__main__':
    main()

