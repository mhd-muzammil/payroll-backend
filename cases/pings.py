"""Taking in location fixes, one at a time or as a backlog.

An engineer's phone loses signal — a basement, a lift, a village stretch — and
the fixes it takes while offline are kept on the phone and posted when the
signal returns. So a fix carries two times: when it HAPPENED, which the phone
knows, and when we RECEIVED it, which only we know.

The phone's time is taken but not trusted. A wrong clock or a tampered request
would otherwise rewrite a day's route, so a timestamp in the future or older
than the backlog we are willing to accept is refused, and received_at is always
stamped here.

Replaying a batch must not double the trail. A phone that posts a backlog, times
out waiting for the answer, and posts it again has sent the same fixes twice —
so each fix carries the phone's own id for it and a repeat is skipped rather
than stored.

A fix taken more than five minutes after the engineer's own Logout, and before
their next duty, is not kept -- see taken_after_logout.
"""

from __future__ import annotations

import datetime
import logging
import math

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

logger = logging.getLogger(__name__)

# A phone's clock is often a little off. Anything further ahead than this is not
# skew, it is wrong, and a fix stamped in the future would sort to the end of
# every route it appears in.
MAX_CLOCK_SKEW_MINUTES = 5

# How much backlog is worth accepting. A phone offline for two days has a route
# nobody is going to act on, and accepting older would let a stale queue rewrite
# a week of history.
MAX_BACKLOG_HOURS = 48

# Most fixes a single batch may carry. A day of duty is about 1,080, so this is
# roughly half a day — enough for a real outage, small enough that one request
# cannot tie up the database.
MAX_BATCH = 500

# Most events one post may carry. A phone notices a handful of things in a day;
# this is room for a long outage's worth, held and sent at once.
MAX_EVENTS = 500

# How long after a fix a duty may have begun and still be the one it was taken
# on: a phone whose clock runs slow stamps its first fixes before the Login.
SLOW_CLOCK = datetime.timedelta(hours=1)


class PingRejected(ValueError):
    """This fix cannot be stored. The message says why, for the client's log."""


def _coord(value, name):
    if value is None:
        raise PingRejected("%s is required." % name)
    try:
        return float(value)
    except (TypeError, ValueError):
        raise PingRejected("Invalid %s." % name)


def coerce_number(value):
    """A float, or None when the value is missing or not a number.

    Public because the case punch endpoints need the same leniency: a phone with
    no fix sends nothing, and that must read as "no position", not as an error.
    """
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def battery_percent(value):
    """0-100, or None. Accepts the 0-1 fraction Capacitor reports as well.

    @capacitor/device gives batteryLevel as 0.0-1.0. Sending it straight through
    would store 1 for a full battery and 0 for an empty one, which reads as 1%
    and is indistinguishable from a dying phone.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    if 0.0 < number <= 1.0:
        number *= 100
    percent = int(round(number))
    if percent < 0 or percent > 100:
        return None
    return percent


def _flag(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "1", "yes"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "0", "no"):
        return False
    return None


def resolve_timestamp(raw, now=None) -> datetime.datetime:
    """When this fix was taken, as far as we are willing to believe.

    Falls back to now when the phone sends nothing — a live ping, which is the
    ordinary case. Refuses a time that is impossible rather than storing it:
    accepting the future breaks every route's ordering, and accepting the distant
    past lets a forgotten queue overwrite settled history.
    """
    now = now or timezone.now()
    if raw in (None, ""):
        return now

    try:
        when = parse_datetime(raw) if isinstance(raw, str) else raw
    except ValueError:
        # Shaped like a time but not one, like 25:61: the parser builds it and
        # raises. Let through, that failed the whole post with a 500, and the
        # phone sent the same post again on every try.
        when = None
    if not isinstance(when, datetime.datetime):
        raise PingRejected("timestamp must be an ISO 8601 datetime.")
    if timezone.is_naive(when):
        when = timezone.make_aware(when)

    if when > now + datetime.timedelta(minutes=MAX_CLOCK_SKEW_MINUTES):
        raise PingRejected("timestamp is in the future.")
    if when < now - datetime.timedelta(hours=MAX_BACKLOG_HOURS):
        raise PingRejected("timestamp is older than %d hours." % MAX_BACKLOG_HOURS)
    return when


def build_ping(employee, payload, case_lookup, now=None):
    """An unsaved LocationPing from one posted fix. Raises PingRejected."""
    from .models import LocationPing

    now = now or timezone.now()
    latitude = _coord(payload.get("latitude"), "latitude")
    longitude = _coord(payload.get("longitude"), "longitude")

    key = payload.get("client_key")
    key = str(key)[:64] if key not in (None, "") else None

    return LocationPing(
        engineer=employee,
        case=case_lookup(payload.get("case_id")),
        latitude=latitude,
        longitude=longitude,
        accuracy=coerce_number(payload.get("accuracy")),
        speed=coerce_number(payload.get("speed")),
        status=str(payload.get("status") or "")[:20],
        battery_level=battery_percent(payload.get("battery_level")),
        is_charging=_flag(payload.get("is_charging")),
        timestamp=resolve_timestamp(payload.get("timestamp"), now),
        received_at=now,
        client_key=key,
        # The phone telling us it had stopped tracking before this fix. It
        # marks the rail; since km_rule's cutover it no longer takes the
        # straight line across out of the kilometres -- see km_rule.
        # bool(), not _flag() alone: _flag returns None for anything it does not
        # recognise, and this column is NOT NULL. Every ping from an app that
        # predates the flag omits it entirely, so None is the ORDINARY case and
        # storing it would 500 the whole tracking endpoint.
        after_gap=bool(_flag(payload.get("after_gap"))),
    )


def register_row(employee, day):
    """The register's record of this engineer's `day`, or None.

    The newest, which is the one the app goes by: a Logout tapped by mistake is
    sometimes put right with a second record, and that day is not over.
    """
    from attendance.models import Attendance

    return Attendance.objects.filter(employee=employee, intime__date=day).order_by("-id").first()


def _recorded_until(employee, duties):
    """Where the recording that `duties` began has ended, or None if it has not.

    `duties` are newest first. Only the last day among them counts, and only a
    Logout ends it: a duty still open has not ended, and `ended_at` of one the
    midnight sweep closed is no more than the last fix the server had.

    The register has its say as well, because the office can put a mistaken
    Logout right there -- clear it, move it, write a second record -- and that
    tells neither the duty nor the phone. No Logout on it, and the day goes on;
    a later one, and it went on until then.
    """
    from attendance import absence

    from . import km_rule

    day = timezone.localtime(duties[0].started_at).date()
    duties = [duty for duty in duties if timezone.localtime(duty.started_at).date() == day]
    if any(duty.is_open or duty.auto_closed for duty in duties):
        return None
    ended = max(duty.ended_at for duty in duties)
    row = register_row(employee, day)
    if row is not None and not absence.is_day_mark(row):
        if row.outtime is None:
            return None
        ended = max(ended, row.outtime)
    return ended + km_rule.CLOCK_SKEW


def taken_after_logout(employee, moments):
    """Those of `moments` that came after this engineer's own Logout, as a set.

    Logout ends the recording: the app says so, and so does the privacy policy.
    A phone the Logout did not reach -- it was made in a browser, or the app
    was closed or had no signal -- goes on taking positions and sending them,
    and the office watched somebody go home.

    Each is judged by the duty it was TAKEN on, never by when it arrived. A fix
    the phone held with no signal was taken on duty however late it comes, and
    one from the evening is still from the evening when the phone delivers it
    after the next morning's Login.

    CLOCK_SKEW past the Logout, the furthest the km rule reaches for a phone
    whose clock runs fast, so nothing the kilometres count is ever refused. And
    when in doubt the fix is stored, as it always was: the phone lets go of
    what it has sent, and nobody can bring it back.
    """
    from .models import DutySession

    moments = set(moments)
    if not moments:
        return set()
    late = set()
    until = {}
    try:
        with transaction.atomic():
            # Newest first, and enough of them for the backlog a phone may hold.
            duties = list(
                DutySession.objects.filter(
                    engineer=employee, started_at__lte=max(moments) + SLOW_CLOCK
                ).order_by("-started_at", "-id")[:20]
            )
            for moment in moments:
                begun = [duty for duty in duties if duty.started_at <= moment + SLOW_CLOCK]
                if not begun:
                    continue
                newest = begun[0].pk
                if newest not in until:
                    until[newest] = _recorded_until(employee, begun)
                if until[newest] is not None and moment > until[newest]:
                    late.add(moment)
    except Exception:  # noqa: BLE001 - never cost anybody a fix
        logger.exception("could not read the duties of engineer %s", employee.pk)
        return set()
    return late


def ingest_batch(employee, payloads, case_lookup):
    """Store a backlog. Returns what happened to each fix, by count.

    Duplicates are filtered before writing rather than caught afterwards: a
    single IntegrityError inside a bulk insert takes the whole batch down with
    it, and a phone retrying a batch it already delivered is the expected case,
    not an error.
    """
    from .models import LocationPing

    if not isinstance(payloads, list):
        raise PingRejected("pings must be a list.")
    if not payloads:
        return {"stored": 0, "duplicates": 0, "rejected": []}
    if len(payloads) > MAX_BATCH:
        raise PingRejected("a batch may carry at most %d fixes." % MAX_BATCH)

    now = timezone.now()
    candidates = []
    rejected = []
    for index, payload in enumerate(payloads):
        if not isinstance(payload, dict):
            rejected.append({"index": index, "reason": "each fix must be an object."})
            continue
        try:
            candidates.append(build_ping(employee, payload, case_lookup, now))
        except PingRejected as exc:
            rejected.append({"index": index, "reason": str(exc)})

    # Skip what we already hold, and what the batch repeats within itself.
    keys = [p.client_key for p in candidates if p.client_key]
    already = set(
        LocationPing.objects.filter(engineer=employee, client_key__in=keys).values_list(
            "client_key", flat=True
        )
    )
    fresh = []
    duplicates = 0
    seen_here = set()
    for candidate in candidates:
        key = candidate.client_key
        if key and (key in already or key in seen_here):
            duplicates += 1
            continue
        if key:
            seen_here.add(key)
        fresh.append(candidate)

    late = taken_after_logout(employee, [fix.timestamp for fix in fresh])
    kept = [fix for fix in fresh if fix.timestamp not in late]
    LocationPing.objects.bulk_create(kept, batch_size=200)
    result = {"stored": len(kept), "duplicates": duplicates, "rejected": rejected}
    # Said apart, never under `rejected`: the phone did nothing wrong, and has
    # to let these go rather than send them again.
    if len(kept) < len(fresh):
        result["after_logout"] = len(fresh) - len(kept)
        logger.info(
            "engineer %s: %s fixes taken after the Logout, not kept",
            employee.pk, result["after_logout"],
        )
    return result


def _place(value):
    """A coordinate, or None. Never an error: where the phone was is a nicety
    on an event, not what it is for."""
    number = coerce_number(value)
    return number if number is not None and math.isfinite(number) else None


def build_event(employee, payload, now):
    """An unsaved PhoneEvent from one posted event. Raises PingRejected."""
    from .models import PhoneEvent

    kind = str(payload.get("kind") or "").strip().lower()
    if kind not in PhoneEvent.KINDS:
        raise PingRejected("unknown kind.")
    key = payload.get("client_key")
    if key in (None, ""):
        raise PingRejected("client_key is required.")

    return PhoneEvent(
        engineer=employee,
        kind=kind,
        # Held events arrive late like held fixes, and are checked the same
        # way: the future and the distant past are refused, not stored.
        at=resolve_timestamp(payload.get("at"), now),
        received_at=now,
        client_key=str(key)[:64],
        latitude=_place(payload.get("latitude")),
        longitude=_place(payload.get("longitude")),
        detail=str(payload.get("detail") or "")[:120],
    )


def ingest_events(employee, payloads):
    """Store what the phone noticed about itself. Returns counts, like a batch.

    Duplicates are filtered first, as for fixes. Two posts of the same event
    racing each other can still both pass that filter, so the insert falls
    back to one row at a time and counts the loser as a duplicate rather than
    failing the phone's whole post.
    """
    from .models import PhoneEvent

    if not isinstance(payloads, list):
        raise PingRejected("events must be a list.")
    if len(payloads) > MAX_EVENTS:
        raise PingRejected("a post may carry at most %d events." % MAX_EVENTS)
    if not payloads:
        return {"stored": 0, "duplicates": 0, "rejected": []}

    now = timezone.now()
    candidates = []
    rejected = []
    for index, payload in enumerate(payloads):
        if not isinstance(payload, dict):
            rejected.append({"index": index, "reason": "each event must be an object."})
            continue
        try:
            candidates.append(build_event(employee, payload, now))
        except PingRejected as exc:
            rejected.append({"index": index, "reason": str(exc)})

    already = set(
        PhoneEvent.objects.filter(
            engineer=employee, client_key__in=[e.client_key for e in candidates]
        ).values_list("client_key", flat=True)
    )
    fresh = []
    duplicates = 0
    seen_here = set()
    for candidate in candidates:
        if candidate.client_key in already or candidate.client_key in seen_here:
            duplicates += 1
            continue
        seen_here.add(candidate.client_key)
        fresh.append(candidate)

    # What the phone noticed is kept after a Logout too -- a "network back" ends
    # an outage that began on duty -- but not where it was.
    late = taken_after_logout(employee, [event.at for event in fresh])
    for event in fresh:
        if event.at in late:
            event.latitude = event.longitude = None

    try:
        with transaction.atomic():
            PhoneEvent.objects.bulk_create(fresh, batch_size=200)
        stored = len(fresh)
    except IntegrityError:
        stored = 0
        for candidate in fresh:
            # A batch of the bulk insert may have handed out ids before the
            # whole of it was rolled back; each row is inserted afresh.
            candidate.pk = None
            try:
                with transaction.atomic():
                    candidate.save(force_insert=True)
                stored += 1
            except IntegrityError:
                duplicates += 1
    return {"stored": stored, "duplicates": duplicates, "rejected": rejected}
