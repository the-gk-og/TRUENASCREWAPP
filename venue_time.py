"""
venue_time.py
=============
Every time in ShowWise is the venue's wall-clock time, stored without a timezone, and the code
reads "now" with ``datetime.now()``. That's only right if the process runs on the venue's
timezone. A Docker container runs on UTC unless told otherwise, which put the whole app 11 hours
out in Sydney: the show caller said 5:33 at 4:33 pm, and reminders and "what's on now" were wrong.

``use_venue_timezone()`` sets the process timezone once at start-up, before anything reads the
clock. The zone is SHOWWISE_TIMEZONE (or CALENDAR_TIMEZONE), defaulting to Australia/Sydney, the
same zone the calendar feeds use. It works on slim images with no system zoneinfo, by pointing at
the ``tzdata`` package's copy of the zone file.
"""
import os
import time

DEFAULT_ZONE = 'Australia/Sydney'


def venue_zone_name() -> str:
    # This runs before config.py loads .env, so read it here too (real environment variables win,
    # the same as config.py), so SHOWWISE_TIMEZONE can live in .env.
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    return (os.environ.get('SHOWWISE_TIMEZONE') or os.environ.get('CALENDAR_TIMEZONE') or DEFAULT_ZONE).strip()


def _zone_file(name: str) -> str | None:
    """Where this zone's data is: the system's zoneinfo, else the tzdata package's copy."""
    if not name or '..' in name or name.startswith('/'):
        return None
    for root in ('/usr/share/zoneinfo', '/usr/lib/zoneinfo', '/usr/share/lib/zoneinfo'):
        path = os.path.join(root, name)
        if os.path.isfile(path):
            return path
    try:
        import tzdata
        path = os.path.join(os.path.dirname(tzdata.__file__), 'zoneinfo', *name.split('/'))
        if os.path.isfile(path):
            return path
    except ImportError:
        pass
    return None


def use_venue_timezone(name: str | None = None) -> str | None:
    """Run this process on the venue's timezone. Returns the zone used, or None if its data
    couldn't be found (the process keeps whatever timezone it had, and a warning is printed)."""
    if not hasattr(time, 'tzset'):                      # Windows: nothing to do
        return None
    name = name or venue_zone_name()
    path = _zone_file(name)
    if not path:
        print(f'WARNING: timezone {name!r} not found; ShowWise times will follow the server clock '
              f'({time.tzname[0]}). Set SHOWWISE_TIMEZONE to a zone like Australia/Sydney.', flush=True)
        return None
    # "Zone/Name" when the system has it (keeps the name in time.tzname), else ":<file>"
    os.environ['TZ'] = name if path.startswith('/usr/') else f':{path}'
    time.tzset()
    return name


def from_utc(utc):
    """A timestamp stored as UTC (columns defaulting to datetime.utcnow) as the venue's wall-clock
    time, the way every other time in ShowWise is shown. None stays None."""
    if utc is None:
        return None
    from datetime import timezone
    return utc.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
