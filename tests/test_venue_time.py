"""The app runs on the venue's timezone even when the server (a Docker container) is on UTC."""
import os
import subprocess
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Prints what the app's datetime.now() says next to the true UTC time, after importing app.py
PROBE = (
    "import app, json; from datetime import datetime, timezone; "
    "print(json.dumps({'now': datetime.now().isoformat(), 'utc': datetime.now(timezone.utc).isoformat()}))"
)


def run(env_extra, code=PROBE):
    env = {k: v for k, v in os.environ.items() if k not in ('SHOWWISE_TIMEZONE', 'CALENDAR_TIMEZONE')}
    env.update(env_extra)
    out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    import json
    return json.loads(out.stdout.strip().splitlines()[-1])


def wall(zone, utc_iso):
    return datetime.fromisoformat(utc_iso).astimezone(ZoneInfo(zone)).replace(tzinfo=None)


def test_utc_server_shows_sydney_time():
    r = run({'TZ': 'UTC'})
    assert abs((datetime.fromisoformat(r['now']) - wall('Australia/Sydney', r['utc'])).total_seconds()) < 5


def test_zone_comes_from_the_setting():
    r = run({'TZ': 'UTC', 'SHOWWISE_TIMEZONE': 'Asia/Tokyo'})
    assert abs((datetime.fromisoformat(r['now']) - wall('Asia/Tokyo', r['utc'])).total_seconds()) < 5


def test_unknown_zone_leaves_the_clock_alone():
    r = run({'TZ': 'UTC', 'SHOWWISE_TIMEZONE': 'Not/AZone'})
    utc = datetime.fromisoformat(r['utc']).astimezone(timezone.utc).replace(tzinfo=None)
    assert abs((datetime.fromisoformat(r['now']) - utc).total_seconds()) < 5


def test_works_without_system_zoneinfo():
    """Slim images have no /usr/share/zoneinfo: the tzdata package's copy is used instead."""
    code = (
        "import os, venue_time, json; from datetime import datetime, timezone; "
        "real = os.path.isfile; os.path.isfile = lambda p: False if p.startswith('/usr/') else real(p); "
        "print(json.dumps({'zone': venue_time.use_venue_timezone(), 'tz': os.environ['TZ'], "
        "'now': datetime.now().isoformat(), 'utc': datetime.now(timezone.utc).isoformat()}))"
    )
    r = run({'TZ': 'UTC'}, code)
    assert r['zone'] == 'Australia/Sydney' and r['tz'].startswith(':') and 'tzdata' in r['tz']
    assert abs((datetime.fromisoformat(r['now']) - wall('Australia/Sydney', r['utc'])).total_seconds()) < 5
