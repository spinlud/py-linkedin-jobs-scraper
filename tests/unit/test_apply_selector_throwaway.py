from linkedin_jobs_scraper.strategies.authenticated_strategy import Selectors


def test_apply_button_selector_includes_testid_fallback() -> None:
    assert '[data-testid="apply-company-website"]' in Selectors.applyBtn
