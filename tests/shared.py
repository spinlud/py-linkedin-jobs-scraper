import sys
from urllib.parse import urlparse

from linkedin_jobs_scraper.events import EventBegin, EventData


def _is_valid_url(url: str) -> bool:
    try:
        urlparse(url)
    except ValueError:
        return False
    else:
        return True


def on_begin(data: EventBegin) -> None:
    assert data.total is None or isinstance(data.total, int)
    assert isinstance(data.total_capped, bool)
    assert isinstance(data.resolved_location, str)


def on_data(data: EventData) -> None:
    assert isinstance(data.query, str)
    assert isinstance(data.location, str)
    assert isinstance(data.resolved_location, str)
    assert isinstance(data.job_id, str)
    assert isinstance(data.link, str)
    assert isinstance(data.apply_link, str)
    assert isinstance(data.title, str)
    assert isinstance(data.company, str)
    assert isinstance(data.company_link, str)
    assert isinstance(data.company_employee_count, str)
    assert isinstance(data.place, str)
    assert isinstance(data.description, str)
    assert isinstance(data.description_html, str)
    assert isinstance(data.date, str)

    assert isinstance(data.insights, list)
    assert isinstance(data.salary, str)
    assert isinstance(data.is_easy_apply, bool)
    assert isinstance(data.applicant_count, str)
    assert isinstance(data.benefits, list)
    assert isinstance(data.reposted, bool)

    assert len(data.resolved_location) > 0
    assert len(data.job_id) > 0
    assert len(data.title) > 0
    assert len(data.company) > 0
    assert len(data.place) > 0
    assert len(data.description) > 0
    assert len(data.description_html) > 0
    assert len(data.date_text) > 0
    assert all(isinstance(e, str) and e for e in data.insights)
    assert all(isinstance(e, str) and e for e in data.benefits)
    assert not (data.is_easy_apply and data.apply_link)
    assert 'linkedin.com' not in urlparse(data.apply_link).netloc

    if len(data.link) > 0:
        assert _is_valid_url(data.link)

    if len(data.company_link) > 0:
        assert _is_valid_url(data.company_link)

    if len(data.apply_link) > 0:
        assert _is_valid_url(data.apply_link)

    if len(data.company_img_link) > 0:
        assert _is_valid_url(data.company_img_link)


def on_single_job_data(data: EventData) -> None:
    assert isinstance(data.query, str)
    assert isinstance(data.location, str)
    assert isinstance(data.resolved_location, str)
    assert isinstance(data.job_id, str)
    assert isinstance(data.link, str)
    assert isinstance(data.apply_link, str)
    assert isinstance(data.title, str)
    assert isinstance(data.company, str)
    assert isinstance(data.company_link, str)
    assert isinstance(data.company_employee_count, str)
    assert isinstance(data.place, str)
    assert isinstance(data.description, str)
    assert isinstance(data.description_html, str)
    assert isinstance(data.date, str)

    assert isinstance(data.insights, list)
    assert isinstance(data.salary, str)
    assert isinstance(data.is_easy_apply, bool)
    assert isinstance(data.applicant_count, str)
    assert isinstance(data.benefits, list)
    assert isinstance(data.reposted, bool)

    # Single-job DATA has no query or location, and no card to read benefits from
    assert data.resolved_location == ''
    assert len(data.job_id) > 0
    assert len(data.link) > 0
    assert len(data.title) > 0
    assert len(data.company) > 0
    assert len(data.place) > 0
    assert len(data.description) > 0
    assert len(data.description_html) > 0
    assert len(data.date_text) > 0
    assert data.benefits == []
    # The single-job tests target a posting whose search record shows a salary or insights
    assert data.salary or data.insights
    assert not (data.is_easy_apply and data.apply_link)
    assert 'linkedin.com' not in urlparse(data.apply_link).netloc

    if len(data.link) > 0:
        assert _is_valid_url(data.link)

    if len(data.company_link) > 0:
        assert _is_valid_url(data.company_link)

    if len(data.apply_link) > 0:
        assert _is_valid_url(data.apply_link)

    if len(data.company_img_link) > 0:
        assert _is_valid_url(data.company_img_link)


def on_error(error: str) -> None:
    print('[ON_ERROR]', error)


def on_invalid_session() -> None:
    print('[ON_INVALID_SESSION]')
    sys.exit(1)


def on_end() -> None:
    print('[ON_END]')
