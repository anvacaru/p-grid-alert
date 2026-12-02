from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from typing import TYPE_CHECKING

from p_grid_alert.datetime_helpers import parse_clock, parse_event_date
from p_grid_alert.pdf_reader import extract_text
from p_grid_alert.smtp_driver import send_alert
from p_grid_alert.utils import RE_DATE_PATTERN, RE_TIME_PATTERN

if TYPE_CHECKING:
    from p_grid_alert.utils import EmailConfig

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class OutageEvent:
    day: str  # as printed in the PDF, e.g. 'Marți, 09.12.2025'
    hours: str | None  # e.g. '09:00 - 17:00'; None if the row has no time range
    excerpt: str


def process_url(url: str, street: str, locality: str, email: EmailConfig) -> None:
    pdf_id = url.split('?')[0].split('/')[-1]

    _LOGGER.info(f'Processing: {pdf_id} file.')
    text = extract_text(url)

    all_events = extract_all_events(text, street, locality)

    if not all_events:
        _LOGGER.info(f'✓ No outages for {street}, {locality}')
        return

    now = datetime.now()
    future_events = [event for event in all_events if is_event_in_future(event, now)]

    if not future_events:
        _LOGGER.info(f'Skipping {len(all_events)} past outage(s) for {street}')
        return

    _LOGGER.warning(f'⚠️  Found {len(future_events)} outage(s) for {street}')
    for event in future_events:
        _LOGGER.warning(f'  - {event.day} at {event.hours}')

    try:
        send_alert(street, url, future_events, email)
    except OSError as err:  # smtplib.SMTPException and socket errors are both OSError
        _LOGGER.warning(f'Could not send alert for {pdf_id}: {type(err).__name__}: {err}')


def extract_all_events(text: str, street: str, locality: str) -> list[OutageEvent]:
    """Return one event per schedule row in `locality` that mentions `street`.

    The PDF lists one outage per row: 'Day, DD.MM.YYYY Locality Streets HH:MM - HH:MM',
    so a row spans from one date to the next. Text before the first date is not a row.
    Matching ignores case and diacritics.
    """
    street_key = _fold(street)
    locality_words = _words(locality)
    date_starts = [m.start() for m in re.finditer(RE_DATE_PATTERN, text)]
    row_bounds = pairwise(date_starts + [len(text)])
    rows = [text[start:end].strip() for start, end in row_bounds]
    return [
        _parse_row(row)
        for row in rows
        if _is_in_locality(row, locality_words) and street_key in _fold(row)
    ]


def is_event_in_future(event: OutageEvent, now: datetime) -> bool:
    """Whether the outage has not ended yet; unparseable dates count as future."""
    end = outage_end(event)
    if end is None:
        _LOGGER.warning(f'Could not parse date from: {event.day}')
        return True  # Send alert if unsure
    return end > now


def outage_end(event: OutageEvent) -> datetime | None:
    """End of the outage; a row without hours lasts the whole day."""
    event_date = parse_event_date(event.day)
    if event_date is None:
        return None

    time_match = re.search(RE_TIME_PATTERN, event.hours) if event.hours else None
    if time_match is None:
        return event_date + timedelta(days=1)

    start, end = (parse_clock(clock) for clock in time_match.groups())
    if end <= start:  # overnight, e.g. '22:00 - 02:00'
        end += timedelta(days=1)
    return event_date + end


def _is_in_locality(row: str, locality_words: list[str]) -> bool:
    """Whether the row's locality column, the words right after the date, is the locality.

    shortcut: the extracted text has no column boundaries, so 'Baru' also matches a
    'Baru Mare' row; telling them apart needs layout-aware PDF extraction.
    """
    after_date = re.sub(RE_DATE_PATTERN, '', row, count=1)
    return _words(after_date)[: len(locality_words)] == locality_words


def _parse_row(row: str) -> OutageEvent:
    day_match = re.match(RE_DATE_PATTERN, row)
    assert day_match is not None, 'rows start at a date by construction'
    time_match = re.search(RE_TIME_PATTERN, row)
    return OutageEvent(
        day=day_match.group(0),
        hours=f'{time_match.group(1)} - {time_match.group(2)}' if time_match else None,
        excerpt=row,
    )


def _words(text: str) -> list[str]:
    """Folded words without punctuation, so 'București, Sector 6' matches 'bucuresti'."""
    return re.findall(r'\w+', _fold(text))


def _fold(text: str) -> str:
    """Lowercase and strip diacritics, so 'Mărăşeşti' matches 'marasesti'."""
    decomposed = unicodedata.normalize('NFKD', text.lower())
    return ''.join(c for c in decomposed if not unicodedata.combining(c))
