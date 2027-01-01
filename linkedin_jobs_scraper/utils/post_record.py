"""Turn the raw pieces read off LinkedIn's post cards into EventPostData fields.

The in-page JavaScript only collects: keys, texts, hrefs and aria-labels, in document order.
Every decision about what those pieces mean is taken here, where it can be tested against
strings shaped like the live page's without a browser.
"""

from __future__ import annotations

import re
from base64 import urlsafe_b64decode
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import NamedTuple, TypedDict
from urllib.parse import unquote, urlsplit

from ..events import EventPostData
from .constants import FEED_URL, JOBS_URL
from .dates import DAYS_PER_MONTH, DAYS_PER_WEEK, DAYS_PER_YEAR
from .job_record import decode_safety_redirect
from .logger import warn
from .text import normalize_spaces


class RawPostLink(TypedDict):
    """A link of a card: an anchor, or the span a reshared post shows in place of one"""

    href: str
    label: str


class RawPostSection(TypedDict):
    """What a card shows from one author up to the next; the first may have no author"""

    author_link: str
    author_texts: list[str]
    header_texts: list[str]
    text: str
    links: list[RawPostLink]
    update_links: list[str]


class RawPostButton(TypedDict):
    label: str
    text: str


class RawPostCard(TypedDict):
    """The pieces collected from one post card.

    key is what follows the card's key prefix. tokens are the component keys that may carry the
    post's id. The links of a section are those of its body, and those of the
    card all it holds.
    """

    key: str
    tokens: list[str]
    sections: list[RawPostSection]
    links: list[RawPostLink]
    buttons: list[RawPostButton]


class PostId(NamedTuple):
    """The URN of a post, and the Snowflake id its creation time is part of"""

    urn: str
    snowflake: int


class _Author(NamedTuple):
    name: str
    headline: str
    link: str
    connection_degree: str
    date_text: str


# Joins the token holding the post's id to the key of its card
_TOKEN_SEPARATOR = '-replaceableCommentTools'

# A protobuf tag is the field's number and its wire type
_VARINT = 0
_LENGTH_DELIMITED = 2
_MAX_VARINT_BYTES = 10

# The number of the token's only field says what the id in it names
_URN_TYPES = {1: 'activity', 2: 'ugcPost'}
_GROUP_POST_FIELD = 3

# A Snowflake id is its creation time in milliseconds, then this many bits of something else
_SNOWFLAKE_SHIFT = 22

_RESHARED_PATH = re.compile(r'^/feed/update/urn:li:(?:share|ugcPost|activity):(?P<id>\d{1,20})/?$')
_JOB_PATH = re.compile(r'^/jobs/view/(?:[^/]*-)?(?P<id>\d+)/?$')
_COMPANY_PATH = re.compile(r'^/(?:company|showcase)/[^/]+')
_AUTHOR_PATH = re.compile(r'^/(?:in|company|school|showcase)/[^/]+')

# The label of a link to a url, which a reshared post's span carries in place of a href
_OPEN_LABEL = re.compile(r'^Open (?P<url>https?://\S+)$')

_AGE = r'now|\d+\s*(?:mo|yr|[smhdwy])'
# The line that ends the header: the age of the post and whether it was edited, each followed
# by a separator, after the co-authors when it has some
_DATE_LINE = re.compile(rf'(?:^|•)\s*(?P<age>{_AGE})\s*•(?P<edited>\s*Edited\s*•?)?\s*$')
_COMPACT_AGE = re.compile(r'^(?P<amount>\d+)\s*(?P<unit>mo|yr|[smhdwy])\b')
_AGE_UNITS = {
    's': timedelta(seconds=1),
    'm': timedelta(minutes=1),
    'h': timedelta(hours=1),
    'd': timedelta(days=1),
    'w': timedelta(days=DAYS_PER_WEEK),
    'mo': timedelta(days=DAYS_PER_MONTH),
    'y': timedelta(days=DAYS_PER_YEAR),
    'yr': timedelta(days=DAYS_PER_YEAR),
}

_CONNECTION_DEGREE = re.compile(r'^(?P<name>.*?)\s*•\s*(?P<degree>(?:1st|2nd|3rd)\+?)$')

# Links an author can add to the header, which are no headline
_AUTHOR_PROMOTIONS = frozenset({'View my services', 'Visit my website'})

_REACTIONS_LABEL = 'Reaction button state:'
_COMMENTS_LABEL = 'Comment'
_REPOSTS_LABEL = 'Repost'
# What an empty count shows
_ZERO_WIDTH_SPACE = '\u200b'


def _clean(text: str) -> str:
    return normalize_spaces(text).strip()


def _clean_body(text: str) -> str:
    return '\n'.join(line.rstrip() for line in text.splitlines()).strip()


def _unique(values: Iterable[str]) -> list[str]:
    """The values that are not empty, each once, in order"""
    return list(dict.fromkeys(value for value in values if value))


def _read_varint(data: bytes, start: int) -> tuple[int, int]:
    """A base-128 varint and where it ends"""
    value = 0
    for index, byte in enumerate(data[start : start + _MAX_VARINT_BYTES]):
        value |= (byte & 0x7F) << (7 * index)
        if byte < 0x80:
            return value, start + index + 1
    raise ValueError('unfinished varint')


def _read_ids(message: bytes) -> list[int]:
    """The ids of a message holding zigzag varints only, in fields numbered from 1"""
    ids: list[int] = []
    position = 0
    while position < len(message):
        tag, position = _read_varint(message, position)
        if tag != (len(ids) + 1) << 3 | _VARINT:
            raise ValueError(f'unexpected tag {tag}')
        value, position = _read_varint(message, position)
        if value & 1 or value == 0:
            raise ValueError('an id is a positive number')
        ids.append(value >> 1)
    return ids


def decode_post_token(token: str) -> PostId:
    """
    Decode the protobuf message a card's component key carries
    :param token: str base64 of either alphabet, without padding
    :return: PostId
    :raises ValueError: when the token does not have a known shape
    """

    normalized = token.replace('+', '-').replace('/', '_').rstrip('=')
    if not re.fullmatch(r'[\w-]+', normalized, re.ASCII):
        raise ValueError('not base64')
    data = urlsafe_b64decode(normalized + '=' * (-len(normalized) % 4))

    tag, position = _read_varint(data, 0)
    length, position = _read_varint(data, position)
    field, wire_type = tag >> 3, tag & 7
    if wire_type != _LENGTH_DELIMITED or position + length != len(data):
        raise ValueError('not one embedded message')

    ids = _read_ids(data[position:])
    if field in _URN_TYPES and len(ids) == 1:
        return PostId(f'urn:li:{_URN_TYPES[field]}:{ids[0]}', ids[0])
    if field == _GROUP_POST_FIELD and len(ids) == 2:
        # The group, then the post within it
        return PostId(f'urn:li:groupPost:{ids[0]}-{ids[1]}', ids[1])
    raise ValueError(f'unknown field {field} with {len(ids)} id(s)')


def _post_id(raw: RawPostCard) -> PostId | None:
    """The id of the card's post, None with a warning when no component key carries a readable one"""
    reason = 'no component key carries it'
    for component_key in raw['tokens']:
        token, separator, rest = component_key.partition(_TOKEN_SEPARATOR)
        if not separator or not rest.startswith(raw['key']):
            continue
        try:
            return decode_post_token(token)
        except ValueError as e:
            reason = str(e)
    warn(f"[post:{raw['key']}] The post's id could not be read, so it has no link: {reason}")
    return None


def _created_at(snowflake: int) -> datetime:
    # Whole seconds: posted_at carries no fraction
    seconds = (snowflake >> _SNOWFLAKE_SHIFT) // 1000
    return datetime.fromtimestamp(seconds, timezone.utc)


def parse_compact_date(text: str, now: datetime) -> str:
    """
    The UTC date of a post's compact age, such as '5m', '3d • Edited' or '1mo'
    :param text: str
    :param now: datetime aware
    :return: str YYYY-MM-DD, approximate from weeks up, '' when the text holds no age
    """

    utc_now = now.astimezone(timezone.utc)
    age = text.strip()
    if re.match(r'now\b', age):
        return utc_now.date().isoformat()

    match = _COMPACT_AGE.match(age)
    if not match:
        return ''
    try:
        return (utc_now - int(match['amount']) * _AGE_UNITS[match['unit']]).date().isoformat()
    except OverflowError:
        return ''


def _without_query(url: str) -> str:
    parts = urlsplit(url)
    return f'{parts.scheme}://{parts.netloc}{parts.path}'


def _is_linkedin(url: str) -> bool:
    host = urlsplit(url).hostname or ''
    return host == 'linkedin.com' or host.endswith('.linkedin.com')


def _linkedin_page(url: str, path: re.Pattern[str]) -> str:
    """A LinkedIn url without its query, '' when it is not one of the pages the path names"""
    return _without_query(url) if _is_linkedin(url) and path.match(urlsplit(url).path) else ''


def _target(link: RawPostLink) -> str:
    """Where a link of a post leads, past LinkedIn's redirect"""
    opened = _OPEN_LABEL.match(link['label'])
    href = link['href'] or (opened['url'] if opened else '')
    return decode_safety_redirect(href) or href


def _valid_targets(links: list[RawPostLink]) -> list[str]:
    targets = []
    for link in links:
        try:
            target = _target(link)
            is_web_page = urlsplit(target).scheme in ('http', 'https')
        except ValueError:
            # Somebody's post can hold a link that is no url
            continue
        if is_web_page:
            targets.append(target)
    return targets


def _job_link(url: str) -> str:
    match = _JOB_PATH.match(urlsplit(url).path) if _is_linkedin(url) else None
    return f'{JOBS_URL}/view/{match["id"]}' if match else ''


def _header(section: RawPostSection) -> _Author:
    """
    Read the header of a post: the author's block, then the headline, the author's own links and
    the date, each a line of its own and all but the date optional.

    A post in a group shows the group in the author's block, and the author on the next line.
    """

    names = [text for text in map(_clean, section['author_texts']) if text]
    lines = [text for text in map(_clean, section['header_texts']) if text]

    date_text = ''
    for index, line in enumerate(lines):
        date = _DATE_LINE.search(line)
        if date:
            date_text = date['age'] + (' • Edited' if date['edited'] else '')
            # Past the date are the texts of whatever the post attaches
            lines = lines[:index]
            break
    else:
        # Without a date nothing says where the header ends, only that it starts by the headline
        lines = lines[:1]

    link = section['author_link']
    if link and urlsplit(link).path.startswith('/groups/'):
        names = lines[:1]
        lines = lines[1:]
        # The name and the degree share the line
        joined = _CONNECTION_DEGREE.match(names[0]) if names else None
        name, degree = (joined['name'], joined['degree']) if joined else ('', '')
        name = name or (names[0] if names else '')
    else:
        name = names[0] if names else ''
        degrees = [match['degree'] for match in map(_CONNECTION_DEGREE.match, names[1:]) if match]
        degree = degrees[0] if degrees else ''

    return _Author(
        name=name,
        headline=next((line for line in lines if line not in _AUTHOR_PROMOTIONS), ''),
        link=_linkedin_page(link, _AUTHOR_PATH),
        connection_degree=degree,
        date_text=date_text,
    )


def _reshared_id(section: RawPostSection) -> tuple[str, str]:
    """The link of a reshared post and when it was posted, both '' when it links no post"""
    for url in section['update_links']:
        link = unquote(_without_query(url))
        match = _RESHARED_PATH.match(urlsplit(link).path)
        if match and _is_linkedin(link):
            return link, _created_at(int(match['id'])).isoformat()
    return '', ''


def _count(buttons: list[RawPostButton], label: str) -> int | None:
    """The count a button shows, 0 when it shows none and None when there is no such button"""
    for button in buttons:
        if button['label'] == label or (label.endswith(':') and button['label'].startswith(label)):
            text = _clean(button['text'].replace(_ZERO_WIDTH_SPACE, '')).replace(',', '')
            if not text:
                return 0
            return int(text) if text.isascii() and text.isdigit() else None
    return None


def parse_post_card(raw: RawPostCard, query: str, now: datetime) -> EventPostData | None:
    """
    Turn a raw post card into the fields of its post
    :param raw: RawPostCard
    :param query: str the search keywords
    :param now: datetime aware, what the post's age is counted back from
    :return: EventPostData, or None when the card holds neither an author nor any content
    """

    sections = raw['sections']
    # A section past the first starts at an author's block, and only that makes a reshare: a
    # post about its author's new position links its own update without one
    outer = sections[0] if sections else None
    inner = sections[1] if len(sections) > 1 else None
    author = _header(outer) if outer else _Author('', '', '', '', '')
    text = _clean_body(outer['text']) if outer else ''
    body_links = [link for section in (outer, inner) if section for link in section['links']]

    job_links = _unique(map(_job_link, _valid_targets(raw['links'])))
    external_links = _unique(
        target for target in _valid_targets(body_links) if not _is_linkedin(target)
    )
    company_links = _unique(
        _linkedin_page(target, _COMPANY_PATH)
        for target in _valid_targets(outer['links'] if outer else [])
    )

    has_author = bool(author.name or author.link)
    if not (has_author or text or inner or job_links or external_links or company_links):
        return None

    reshared = _header(inner) if inner else None
    reshared_link, reshared_posted_at = _reshared_id(inner) if inner else ('', '')
    post_id = _post_id(raw)
    created_at = _created_at(post_id.snowflake) if post_id else None

    return EventPostData(
        query=query,
        link=f'{FEED_URL}update/{post_id.urn}/' if post_id else '',
        urn=post_id.urn if post_id else '',
        author_name=author.name,
        author_headline=author.headline,
        author_link=author.link,
        author_connection_degree=author.connection_degree,
        date=created_at.date().isoformat()
        if created_at
        else parse_compact_date(author.date_text, now),
        posted_at=created_at.isoformat() if created_at else '',
        date_text=author.date_text,
        text=text,
        reshared_author_name=reshared.name if reshared else '',
        reshared_author_headline=reshared.headline if reshared else '',
        reshared_author_link=reshared.link if reshared else '',
        reshared_text=_clean_body(inner['text']) if inner else '',
        reshared_link=reshared_link,
        reshared_posted_at=reshared_posted_at,
        job_links=job_links,
        external_links=external_links,
        company_links=company_links,
        reactions_count=_count(raw['buttons'], _REACTIONS_LABEL),
        comments_count=_count(raw['buttons'], _COMMENTS_LABEL),
        reposts_count=_count(raw['buttons'], _REPOSTS_LABEL),
    )
