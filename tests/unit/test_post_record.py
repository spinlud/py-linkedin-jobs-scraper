"""What the parser makes of the raw pieces of a post card.

The cards have the shapes captured from LinkedIn's Content search, with every name, address,
text and id invented. The self-linked card and the reshares of a ugcPost and an activity are put
together from captured parts, since no captured page held one.
"""

from __future__ import annotations

import logging
from base64 import b64encode
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from linkedin_jobs_scraper.events import EventPostData
from linkedin_jobs_scraper.utils.post_record import (
    RawPostButton,
    RawPostCard,
    RawPostLink,
    RawPostSection,
    decode_post_token,
    parse_compact_date,
    parse_post_card,
)
from tests.post_ids import snowflake, token

NOW = datetime(2026, 8, 23, 12, tzinfo=timezone.utc)
KEY = 'kA1b2C3-d4_E5'
POSTED = '2026-08-20T09:30:15'
POST_ID = snowflake(POSTED)
RESHARED_ID = snowflake('2026-08-13T18:05:00')
LINKEDIN = 'https://www.linkedin.com'
SAFETY = f'{LINKEDIN}/safety/go/?url='


def _component_key(value: str, key: str = KEY) -> str:
    return f'{value}-replaceableCommentTools{key}FeedType_FLAGSHIP_SEARCH'


def _link(href: str = '', label: str = '') -> RawPostLink:
    return {'href': href, 'label': label}


def _section(**fields: object) -> RawPostSection:
    section: RawPostSection = {
        'author_link': f'{LINKEDIN}/in/ada-example/?miniProfile=abc',
        'author_texts': ['Ada Example', '• 3rd+'],
        'header_texts': ['Head of Engineering at Acme', '3d • '],
        'text': 'We are hiring.\nWrite to me!',
        'links': [],
        'update_links': [],
    }
    section.update(fields)  # type: ignore[typeddict-item]  # any of its fields
    return section


INNER_AUTHOR = {
    'author_link': f'{LINKEDIN}/in/bob-sample/',
    'author_texts': ['Bob Sample', '• 2nd'],
    'header_texts': ['Technical Leader @ Acme', '1w • '],
}


def _buttons(reactions: str, comments: str, reposts: str) -> list[RawPostButton]:
    return [
        {'label': 'Follow Ada Example', 'text': 'Follow'},
        {'label': 'Reaction button state: no reaction', 'text': reactions},
        {'label': 'Open reactions menu', 'text': ''},
        {'label': 'Comment', 'text': comments},
        {'label': 'Repost', 'text': reposts},
    ]


def _card(
    *sections: RawPostSection,
    post_token: str | None = None,
    links: list[RawPostLink] | None = None,
    buttons: list[RawPostButton] | None = None,
) -> RawPostCard:
    sections = sections or (_section(),)
    return {
        'key': KEY,
        'tokens': [_component_key(token(1, POST_ID) if post_token is None else post_token)],
        'sections': list(sections),
        'links': [link for section in sections for link in section['links']] + (links or []),
        'buttons': _buttons('8', '\u200b', '1,204') if buttons is None else buttons,
    }


def _parse(raw: RawPostCard) -> EventPostData:
    post = parse_post_card(raw, 'engineer', NOW)
    assert post is not None
    return post


def test_a_person_s_post_with_an_attached_job() -> None:
    job = f'{LINKEDIN}/jobs/view/4438239210/?trackingId=q%2Fw%3D%3D&isJobSearch=false'
    # The attached job's own texts follow the date when the post has no body
    section = _section(header_texts=['Head of Engineering at Acme', '3d • ', 'Developer', 'Rome'])

    assert _parse(_card(section, links=[_link(job), _link(job)])) == EventPostData(
        query='engineer',
        link=f'{LINKEDIN}/feed/update/urn:li:activity:{POST_ID}/',
        urn=f'urn:li:activity:{POST_ID}',
        author_name='Ada Example',
        author_headline='Head of Engineering at Acme',
        author_link=f'{LINKEDIN}/in/ada-example/',
        author_connection_degree='3rd+',
        date='2026-08-20',
        posted_at='2026-08-20T09:30:15+00:00',
        date_text='3d',
        text='We are hiring.\nWrite to me!',
        job_links=[f'{LINKEDIN}/jobs/view/4438239210'],
        external_links=[],
        company_links=[],
        reactions_count=8,
        comments_count=0,
        reposts_count=1204,
    )


@pytest.mark.parametrize('page', ['company', 'school', 'showcase'])
def test_a_company_s_post_has_no_headline_and_no_degree(page: str) -> None:
    post = _parse(
        _card(
            _section(
                author_link=f'{LINKEDIN}/{page}/acme/',
                author_texts=['Acme'],
                header_texts=['1h • '],
            )
        )
    )

    assert (post.author_name, post.author_headline) == ('Acme', '')
    assert (post.author_link, post.author_connection_degree) == (f'{LINKEDIN}/{page}/acme/', '')


def test_a_group_post_names_its_author_and_not_the_group() -> None:
    post = _parse(
        _card(
            _section(
                author_link=f'{LINKEDIN}/groups/40000001/?q=highlightedFeedForGroups',
                author_texts=['Jobs Everywhere'],
                header_texts=['Ada Example • 3rd+', '1h • '],
            ),
            post_token=token(3, 40000001, POST_ID),
        )
    )

    assert post.author_name == 'Ada Example'
    assert post.author_connection_degree == '3rd+'
    assert (post.author_headline, post.author_link) == ('', '')
    assert post.urn == f'urn:li:groupPost:40000001-{POST_ID}'
    assert post.link == f'{LINKEDIN}/feed/update/{post.urn}/'
    assert post.posted_at == f'{POSTED}+00:00'


@pytest.mark.parametrize(
    'line, expected',
    [
        ('3d • ', '3d'),
        ('now • ', 'now'),
        ('1mo • Edited • ', '1mo • Edited'),
        ('with 3 others• 4w • Edited • ', '4w • Edited'),
        ('with Acme• 1w • ', '1w'),
    ],
)
def test_the_date_text_holds_the_age_and_the_edit_only(line: str, expected: str) -> None:
    post = _parse(_card(_section(header_texts=['Head of Engineering', line])))

    assert post.date_text == expected
    assert post.author_headline == 'Head of Engineering'


@pytest.mark.parametrize('promotion', ['View my services', 'Visit my website'])
def test_the_author_s_own_link_is_neither_the_headline_nor_an_external_link(
    promotion: str,
) -> None:
    website = _link(f'{SAFETY}https%3A%2F%2Fada%2Eexample%2F', promotion)
    lines = ['Head of Engineering', promotion, '11mo • Edited • ']

    post = _parse(_card(_section(header_texts=lines), links=[website]))
    assert (post.author_headline, post.date_text) == ('Head of Engineering', '11mo • Edited')
    assert post.external_links == []

    without_headline = _parse(_card(_section(header_texts=lines[1:]), links=[website]))
    assert without_headline.author_headline == ''


@pytest.mark.parametrize('kind', ['share', 'ugcPost', 'activity'])
def test_a_reshare_is_kept_apart_from_the_post_it_reshares(kind: str) -> None:
    inner = _section(
        **INNER_AUTHOR,
        text='Open role on my team',
        links=[
            _link(label='Open https://careers.example/role?id=7'),
            _link(label='View hashtag: #hiring'),
            _link(label='View company: Acme'),
        ],
        update_links=[f'{LINKEDIN}/feed/update/urn:li:{kind}:{RESHARED_ID}/?utm=x'],
    )
    outer = _section(
        links=[
            _link(f'{SAFETY}https%3A%2F%2Fcareers%2Eexample%2Frole%3Fid%3D7&urlhash=a', 'Open x'),
            _link(f'{LINKEDIN}/company/acme/?a=1', 'View company: Acme'),
        ]
    )
    job = _link(f'{LINKEDIN}/jobs/view/4438239210/?trackingId=q')

    post = _parse(_card(outer, inner, links=[job]))

    assert post.author_name == 'Ada Example'
    assert post.text == 'We are hiring.\nWrite to me!'
    assert post.reshared_author_name == 'Bob Sample'
    assert post.reshared_author_headline == 'Technical Leader @ Acme'
    assert post.reshared_author_link == f'{LINKEDIN}/in/bob-sample/'
    assert post.reshared_text == 'Open role on my team'
    assert post.reshared_link == f'{LINKEDIN}/feed/update/urn:li:{kind}:{RESHARED_ID}/'
    assert post.reshared_posted_at == '2026-08-13T18:05:00+00:00'
    assert post.job_links == [f'{LINKEDIN}/jobs/view/4438239210']
    assert post.external_links == ['https://careers.example/role?id=7']
    assert post.company_links == [f'{LINKEDIN}/company/acme/']


@pytest.mark.parametrize(
    'url',
    [
        f'{LINKEDIN}/feed/update/urn:li:other:7/',
        f'https://elsewhere.example/feed/update/urn:li:share:{RESHARED_ID}/',
    ],
)
def test_a_reshare_without_a_readable_link_keeps_its_other_fields(url: str) -> None:
    inner = _section(**INNER_AUTHOR, update_links=[url])

    post = _parse(_card(_section(), inner))

    assert post.reshared_author_name == 'Bob Sample'
    assert (post.reshared_link, post.reshared_posted_at) == ('', '')


def test_a_new_position_that_links_its_own_update_is_no_reshare() -> None:
    update = f'{LINKEDIN}/feed/update/urn:li:activity:{POST_ID}/'
    section = _section(text='I am starting a new position!', update_links=[update])

    post = _parse(_card(section, links=[_link(update)]))

    assert post.author_name == 'Ada Example'
    assert post.text == 'I am starting a new position!'
    assert {name: value for name, value in post._asdict().items() if 'reshared' in name} == {
        'reshared_author_name': '',
        'reshared_author_headline': '',
        'reshared_author_link': '',
        'reshared_text': '',
        'reshared_link': '',
        'reshared_posted_at': '',
    }


def test_external_links_are_the_off_site_ones_of_the_text_once_each() -> None:
    post = _parse(
        _card(
            _section(
                links=[
                    _link(
                        f'{SAFETY}https%3A%2F%2Flnkd%2Ein%2FaBcD&mt=1', 'Open https://lnkd.in/aBcD'
                    ),
                    _link('mailto:jobs@acme.example', 'Open mailto:jobs@acme.example'),
                    _link(f'{LINKEDIN}/search/results/all/?keywords=%23hiring', 'View hashtag: #x'),
                    _link(f'{LINKEDIN}/in/bob-sample/', 'View Bob Sample'),
                    _link('http://[acme', 'Open http://[acme'),
                    _link(f'{SAFETY}https%3A%2F%2Facme%2Eexample%2Fjobs', ''),
                    _link(
                        f'{SAFETY}https%3A%2F%2Flnkd%2Ein%2FaBcD&mt=2', 'Open https://lnkd.in/aBcD'
                    ),
                ]
            )
        )
    )

    assert post.external_links == ['https://lnkd.in/aBcD', 'https://acme.example/jobs']


def test_job_links_are_rebuilt_from_the_id_in_card_order() -> None:
    post = _parse(
        _card(
            _section(
                links=[
                    _link(f'{LINKEDIN}/jobs/view/developer-at-acme-22/?isJobSearch=true'),
                    _link(label=f'Open {LINKEDIN}/jobs/view/11'),
                    _link('https://acme.example/jobs/view/33'),
                ]
            ),
            links=[_link('https://it.linkedin.com/jobs/view/22/?trackingId=b')],
        )
    )

    assert post.job_links == [f'{LINKEDIN}/jobs/view/22', f'{LINKEDIN}/jobs/view/11']


def test_company_links_are_those_the_text_mentions_once_each() -> None:
    post = _parse(
        _card(
            _section(
                author_link=f'{LINKEDIN}/company/author/',
                links=[
                    _link(f'{LINKEDIN}/company/acme/?trk=a'),
                    _link(f'{LINKEDIN}/company/globex/'),
                    _link(f'{LINKEDIN}/company/acme/'),
                ],
            ),
            links=[_link(f'{LINKEDIN}/company/author/')],
        )
    )

    assert post.company_links == [f'{LINKEDIN}/company/acme/', f'{LINKEDIN}/company/globex/']


def test_the_text_keeps_its_paragraphs() -> None:
    post = _parse(_card(_section(text='\n Hiring \u00a0\n\n- Rust\n- Go  \n')))

    assert post.text == 'Hiring\n\n- Rust\n- Go'


def test_an_empty_count_is_zero_and_a_missing_or_unreadable_one_is_none() -> None:
    post = _parse(_card(buttons=_buttons('\u200b', '', 'many')[:5]))
    assert (post.reactions_count, post.comments_count, post.reposts_count) == (0, 0, None)

    post = _parse(_card(buttons=_buttons('3', '4', '5')[:3]))
    assert (post.reactions_count, post.comments_count, post.reposts_count) == (3, None, None)


@pytest.mark.parametrize(
    'post_token, urn',
    [
        # Field 1, 11 bytes: 08 and the zigzag varint of 7469712345678901234
        ('CgsI5L_TqKvz36nPAQ', 'urn:li:activity:7469712345678901234'),
        (token(1, POST_ID), f'urn:li:activity:{POST_ID}'),
        (token(2, POST_ID), f'urn:li:ugcPost:{POST_ID}'),
        (token(3, 40000001, POST_ID), f'urn:li:groupPost:40000001-{POST_ID}'),
    ],
)
def test_a_token_decodes_to_the_urn_its_field_names(post_token: str, urn: str) -> None:
    assert decode_post_token(post_token).urn == urn


def test_a_token_of_either_base64_alphabet_decodes() -> None:
    # The id gives the token a character the two alphabets write differently
    url_safe = next(t for i in range(4096) if '-' in (t := token(1, POST_ID + i)))
    standard = url_safe.replace('-', '+').replace('_', '/')
    padded = standard + '=' * (-len(standard) % 4)

    assert decode_post_token(url_safe) == decode_post_token(standard) == decode_post_token(padded)


MALFORMED_TOKENS = {
    'empty': '',
    'not base64': '***',
    'an impossible length': 'abcde',
    'an unknown field': token(4, POST_ID),
    'a group without a post': token(3, POST_ID),
    'two ids for one post': token(1, POST_ID, POST_ID),
    'cut short': token(1, POST_ID)[:-4],
    'an unfinished varint': b64encode(b'\x0a\x02\x08\x80').decode(),
    'a varint outside the message': b64encode(b'\x08\x02').decode(),
    'another tag inside': b64encode(b'\x0a\x02\x10\x02').decode(),
    'a negative id': b64encode(b'\x0a\x02\x08\x03').decode(),
    'no id': b64encode(b'\x0a\x00').decode(),
    'a zero id': b64encode(b'\x0a\x02\x08\x00').decode(),
}


@pytest.mark.parametrize('post_token', MALFORMED_TOKENS.values(), ids=MALFORMED_TOKENS)
def test_a_malformed_token_warns_and_leaves_the_post_without_a_link(
    post_token: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        post = _parse(_card(post_token=post_token))

    assert (post.urn, post.link, post.posted_at) == ('', '', '')
    # The age of the post still says the day
    assert post.date == '2026-08-20'
    assert post.author_name == 'Ada Example'
    assert "The post's id could not be read" in caplog.text


@pytest.mark.parametrize(
    'tokens', [[], ['translatable'], [_component_key(token(1, POST_ID), 'anotherCard')]]
)
def test_a_card_without_a_token_of_its_own_has_no_link(
    tokens: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    raw = _card()
    raw['tokens'] = tokens

    with caplog.at_level(logging.WARNING):
        assert _parse(raw).link == ''
    assert 'no component key carries it' in caplog.text


def test_the_post_s_day_is_the_one_in_utc() -> None:
    late = snowflake('2026-08-20T23:59:59')

    post = _parse(_card(post_token=token(1, late)))

    assert (post.date, post.posted_at) == ('2026-08-20', '2026-08-20T23:59:59+00:00')
    assert datetime.fromisoformat(post.posted_at).utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    'text, expected',
    [
        ('now', '2026-08-23'),
        ('1m', '2026-08-23'),
        ('59m', '2026-08-23'),
        ('11h', '2026-08-23'),
        ('13h', '2026-08-22'),
        ('3d', '2026-08-20'),
        ('3d • Edited', '2026-08-20'),
        ('1w', '2026-08-16'),
        ('1mo', '2026-07-24'),
        ('2yr', '2024-08-23'),
        ('1y', '2025-08-23'),
        ('', ''),
        ('Edited', ''),
        ('5min', ''),
        ('99999999999d', ''),
    ],
)
def test_a_compact_age_is_counted_back_from_now(text: str, expected: str) -> None:
    assert parse_compact_date(text, NOW) == expected


def test_a_compact_age_is_counted_back_in_utc() -> None:
    # Already the 24th in Tokyo
    tokyo = datetime(2026, 8, 24, 8, tzinfo=timezone(timedelta(hours=9)))

    assert parse_compact_date('1m', tokyo) == '2026-08-23'


def test_a_card_with_neither_an_author_nor_content_is_no_post() -> None:
    nothing = _section(author_link='', author_texts=[], header_texts=[], text=' \n')

    assert parse_post_card(_card(nothing), 'engineer', NOW) is None
    assert parse_post_card({**_card(), 'sections': []}, 'engineer', NOW) is None


def test_a_card_of_one_kind_of_content_is_still_a_post() -> None:
    nothing = _section(author_link='', author_texts=[], header_texts=[], text='')
    job = _link(f'{LINKEDIN}/jobs/view/11/')
    with_text, with_author = deepcopy(nothing), deepcopy(nothing)
    with_text['text'] = 'Hiring'
    with_author['author_texts'] = ['Ada Example']

    assert _parse(_card(with_text)).text == 'Hiring'
    assert _parse(_card(with_author)).author_name == 'Ada Example'
    assert _parse(_card(nothing, links=[job])).job_links == [f'{LINKEDIN}/jobs/view/11']
