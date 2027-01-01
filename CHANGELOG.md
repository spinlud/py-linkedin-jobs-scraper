# Changelog

Notable releases of `linkedin-jobs-scraper` are recorded here, in the format of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [10.3.0] - 2027-01-01

### Added

- Hiring posts search: `scrape_posts()` and `scrape_posts_async()` take a `PostQuery` (or a list) and
  emit an `EventPostData` on the new `Events.POST_DATA` for each post, with its author, text, dates,
  links, counts and the post it reshares. By default it searches the latest posts LinkedIn classifies
  as "Job posts"; `PostQueryFilters` changes that (`job_posts_only`, `sort_by` with
  `PostSortFilters`) and filters by `time`, `author_title` and `author_company_id`. `limit=0` stops at
  500 posts.
- CLI: `lijs posts <query>`, with `--limit`, `--time`, `--sort`, `--all-posts`, `--author-title`,
  `--author-company-id` and the driver and output flags of the other commands. Its table shows one
  field per line unless `--fields` is given.

  **Privacy:** posts name their authors and link to their profiles, and the CLI's `json`, `jsonl` and
  `csv` output includes them by default. Pass `--fields` to leave them out.

### Changed

- CLI: the `table` format removes terminal control characters from every value, not only from
  `hiring_team`. Newlines are kept in the vertical layout with `--raw`. `json`, `jsonl` and `csv` are
  unchanged.

## [10.2.0] - 2026-12-30

### Added

- `EventData` has ten new fields, on a search and on a single job: `is_verified`, `is_promoted`,
  `is_actively_reviewing`, `is_early_applicant`, `company_industry`, `company_followers`,
  `company_linkedin_members`, `company_description`, `job_post_benefits` and `hiring_team`. The
  signals only a search result card can deny are `None` (unknown) on a single job. `benefits` is
  unchanged.
- `HiringTeamMember` (from `linkedin_jobs_scraper.events`), the items of `hiring_team`: `name`,
  `headline`, `profile_link`, `connection_degree` and `role`.

  **Privacy:** `hiring_team` names real people and links to their profiles, and the CLI's `json`,
  `jsonl` and `csv` output includes it by default. Pass `--fields` without `hiring_team` to leave
  it out.

## [10.1.3] - 2026-12-30

### Fixed

- `skip_promoted_jobs` (`--skip-promoted-jobs`) again skips jobs that LinkedIn marks as promoted
  only in the detail panel.

## [10.1.2] - 2026-12-29

### Fixed

- `scrape_job()`, `scrape_job_async()` and `lijs job` fill `salary` and `insights` again. They
  came back empty because LinkedIn links those pills to its bare origin on the single job page.

## [10.1.1] - 2026-12-23

### Fixed

- `interactive_login` (`--interactive-login`) no longer opens a sign-in window for a signed-in
  profile when LinkedIn answers the session check with HTTP 429, cannot be reached, or the browser
  fails while checking. The run stops with a `RuntimeError` saying to try again later (the CLI
  prints it as one `error:` line and exits `1`).

## [10.1.0] - 2026-12-23

### Added

- `ChromeNotFoundError` (a `FileNotFoundError`, from `linkedin_jobs_scraper.exceptions`) when
  Google Chrome is not installed or `chrome_path` does not exist, with a message saying to
  install Chrome or pass `chrome_path` (`--chrome-path`) instead of Patchright's
  `patchright install chrome` hint. A missing `chrome_path` is refused before any browser starts;
  `run()` and `scrape_job()` raise it instead of emitting an `ERROR` event, and the CLI prints it
  as one `error:` line. The README has a new Troubleshooting section for it.

## [10.0.3] - 2026-12-07

### Changed

- An external job with no apply button (such as a closed posting) logs it at `DEBUG`; its
  `apply_link` stays `''`. The README lists every case where `apply_link` is `''`.
- README: documents `EventData.job_index` as a position within its result page, and that
  LinkedIn applies the workplace filter loosely.

### Fixed

- CLI: `lijs job` and `lijs jobs` exit `1` when a scrape emits an `ERROR` event, even when other
  jobs were written, and `lijs job` exits `1` with `❌ error: could not load job <job-id>` when
  the job was neither delivered nor found missing. Exit codes `2` and `3` still take precedence.
- CLI: the `❌ error:` line shows only the first line of the error; the traceback is printed once,
  by the library logger.
- CLI: prints `1 result` rather than `1 results`.
- Pagination: a search whose total LinkedIn reports exactly (not as `99+`) stops once its pages
  cover that total, instead of opening an empty next page, waiting for it and logging
  `Pagination failed, retrying`.
- README: the Programmatic example gives its first query search keywords and registers its
  `on_metrics` callback, and the CLI `jobs` example uses a real location instead of `"Remote"`.

## [10.0.2] - 2026-12-04

### Changed

- README: Byteful added to the sponsors.

## [10.0.1] - 2026-12-03

### Changed

- README: shorter Requirements section.

## [10.0.0] - 2026-12-03

### Added

- `run_async` and `scrape_job_async`, to await from a running event loop such as Jupyter's.
- A callback can be a coroutine function; the run awaits it before going on.
- `chrome_path` and `chrome_args` parameters of `LinkedinScraper`, and `--chrome-path` on the CLI.
  `chrome_args` are appended to the package's flags; `--user-data-dir`, `--headless`,
  `--user-agent`, `--proxy-server`, `--lang`, `--enable-automation`, `--disable-blink-features`,
  `--password-store`, `--remote-debugging-port`, `--remote-debugging-address` and
  `--remote-debugging-pipe` raise `ValueError`, with one dash or two and in any case.
- A `proxy` URL parameter of `LinkedinScraper` and `sign_in`, and `--proxy` with `LI_PROXY` as its
  fallback on the CLI. Its credentials are never printed; a proxy that refuses them raises
  `ProxyAuthenticationError`.
- `PageStructureError`, raised when LinkedIn's page no longer has the structure the scraper reads:
  5 jobs in a row fail with the session held and nothing throttled, or a results page shows jobs
  but none of their ids can be read. It ends the run, which used to go on failing every job or
  report "No jobs found"; the CLI prints it on one line and exits with code `1`.
- A warning, once a run, when the signed in account shows LinkedIn in another language than
  English. The README now requires an English interface: other languages leave fields read from
  LinkedIn's text empty.

### Changed

- The installed Google Chrome is driven through Patchright instead of Selenium and chromedriver:
  no driver is resolved or downloaded, and Chromium is not supported.
- `run` and `scrape_job` raise `RuntimeError` when called inside a running event loop.
- `LinkedinScraper` raises `ValueError` for a `headless` that is not a bool.
- The queries of a run go one after another, each in its own browser.
- `has_credentials` and `ensure_session` of `linkedin_jobs_scraper.login` are coroutines.
- Chrome starts sandboxed, except as root on Linux: in a container where the sandbox cannot start
  (no user namespaces), pass `chrome_args=['--no-sandbox']`. 9.x always passed `--no-sandbox`.
- Chrome starts with WebGL, storage partitioning and a
  1920x1080 screen in headless, as a person's Chrome has them. It no longer ignores certificate
  errors, and refuses downloads.

### Removed

- The `chrome_executable_path`, `chrome_binary_location`, `chrome_options` and `max_workers`
  parameters of `LinkedinScraper`, and the `executable_path` and `binary_location` parameters of
  `sign_in`.
- The `--chrome-executable-path` and `--chrome-binary-location` CLI flags.
- `ChromedriverResolutionException`.
- `LinkedinScraper.emit`: events reach callbacks registered with `on`.

### Fixed

- A session LinkedIn refused mid-run that no credential could replace now aborts the run with
  `INVALID_SESSION` and `InvalidCookieException`, instead of skipping the location silently.
- A feed that fails to open while a session is being reissued skips the location instead of
  aborting the run with `InvalidCookieException`.
- A job that times out on a session LinkedIn cleared ends the page and rebuilds the session,
  instead of failing every job left on it.
- A cookie the browser refuses to set or read is logged by its name and the error's type only,
  never with the browser's message, which can quote the cookie. A remember-me cookie `lijs login`
  cannot read is reported as a warning instead of silently taken for absent.
- `sign_in` accepts a profile path with `..` in it, and a sign in that cannot create the profile
  leaves a parent directory it created in place if anything else has written to it.
- Every job ended in "Timeout on loading job details": LinkedIn no longer keys the "About the
  job" section by the job id. It is found as the posting in the column holding a link to the job,
  whatever the account's language.
- LinkedIn's new logged out home and sign in pages are recognised as logged out again: they no
  longer carry the classes the scraper looked for, so a session refused onto them skipped the
  location instead of authenticating again. A sign in path counts only in the url's path, never
  in its query string, and the signed in navigation is recognised by more than one anchor.
- The company of a job (its employee count) is found by its link, not by a key built from the
  job id, and a company bio arriving before the posting on the single job page is no longer read
  as the job description.
- The location applied to a search is read from the location control's text, which does not
  depend on the English "Location" label.
- A page that navigates off LinkedIn while the session is checked is no longer taken for a lost
  session, which made the run authenticate again.
- A search with a `limit` stops paginating when LinkedIn repeats its last page of results, or at
  1000 results, instead of opening page after page of jobs it has already seen.
- A throttled or failed load while LinkedIn issues a session from the remember me cookie skips the
  location instead of ending the run with `INVALID_SESSION`.
- A job list that cannot be read for a moment keeps the ids already read, and one never read
  is reported as unreadable instead of as no jobs found.
- A location control that paints after the cards, or cookies that cannot be read, are no longer
  taken for a wrong location or a lost session.
- A browser that exits mid-query ends that query with an `ERROR` event, instead of waiting out
  every remaining job and ending as if the search were done; the next query opens a new browser.
- A location name is no longer skipped as "The location textbox never appeared" after one lost
  click, nor as "matches no LinkedIn location" when the picker's textbox kept part of the
  account's location, its suggestions were throttled, or the suggestions could never be read. The
  picker gets a second click, the textbox is read back and typed into once more, a refused
  suggestions request slows the run, and a picker that fails gets its page reloaded once. A name
  with no match is asked again on its next search instead of being remembered as unknown.
- Ctrl-C while the headless User-Agent is probed reaches the caller even when the probe's browser
  then fails to close, and Ctrl-C in a callback no longer asks the page for one more reading.
- `apply_link` is no longer empty for an external job whose apply control is a button rather than
  a link: its site is read from LinkedIn's answer to the click, and the "Share your profile?"
  modal the click opens is dismissed with Escape, never confirmed.
- `on` accepts any callback that can be called with the event's arguments, such as one with
  parameters of its own defaults, and refuses one with keyword-only parameters. A `once`
  callback runs once even when a later callback raises, and a callback added or removed by
  another takes effect from the next event.

### Migrating from 9.x

| 9.x | Now |
|---|---|
| `chrome_executable_path`, `chrome_binary_location` | `chrome_path`, the Chrome binary; no chromedriver |
| `chrome_options` | `chrome_args`, a list of flags |
| `--chrome-executable-path`, `--chrome-binary-location` | `--chrome-path` |
| `sign_in(executable_path=..., binary_location=...)` | `sign_in(chrome_path=...)` |
| `max_workers` | none: the queries run one after another |
| `--no-sandbox` always passed | sandboxed except as root on Linux; `chrome_args=['--no-sandbox']` to turn it off |

## [9.1.1] - 2026-11-26

### Changed

- The search loop of `AuthenticatedStrategy` is split into named steps. Searches, events and log
  messages are unchanged.

## [9.1.0] - 2026-11-26

### Changed

- The public names of the package, `events`, `exceptions`, `filters` and `query` are declared in
  `__all__`: `from linkedin_jobs_scraper import *` no longer imports submodules. Explicit imports
  work as before.
- The `Strategy` base class of `linkedin_jobs_scraper.strategies` is removed:
  `AuthenticatedStrategy` is the one strategy, and it refuses new attributes.
- An `ERROR` event for a page that does not answer as expected names the field and the type of
  what it held.

### Fixed

- A programming error behind a browser call is an `ERROR` event, or reaches the caller of a login,
  instead of being taken for a browser that failed.

## [9.0.2] - 2026-11-25

### Added

- Python 3.15 is supported.

### Fixed

- An exception in a `DATA` callback during a search reaches the caller of `run` as
  `CallbackException`, instead of becoming an `ERROR` event while the search goes on.
- Ctrl-C stops `scrape_job`, `sign_in` and `has_credentials`, instead of becoming an `ERROR` event or
  being swallowed.
- `KeyboardInterrupt` and `SystemExit` raised in a callback reach the caller as they are, instead of
  wrapped in `CallbackException`.
- A `company_jobs_url` without a company id says that it is invalid, instead of that it must be a
  valid url.
- `run` with `options` but no locations on either side searches the account's current location,
  instead of failing.

## [9.0.1] - 2026-11-24

### Changed

- **No location means the account's current location, and Worldwide is gone.** The new search page
  offers no worldwide search: `geoId=92000000`, no `geoId` and every other way of asking for one
  leave the location the account last searched applied. So a search without a location (the
  default when no `locations` are given) now sends no `geoId` and searches the account's current
  location, and an explicit `'Worldwide'` is warned and skipped. 9.0.0 sent `92000000`, which
  LinkedIn silently ignored.

### Added

- `EventBegin` and `EventData` carry `resolved_location`: the location LinkedIn applied to the
  search, read from the page (`''` when unreadable, and for a single job). The CLI shows it on the
  `📍` line when it differs from the requested one (`📍 San Franci → San Francisco Bay Area`), and
  jsonl, json and csv output include it.
- `EventBegin` carries the requested `location`, as `EventData` does.
- A location resolved by name is checked against the location LinkedIn applied to the results
  page, compared on the first comma-separated segment. On a mismatch the page is re-opened once,
  then the location is warned and skipped, rather than returning jobs from another place.
- `--location Remote` (or `locations=['Remote']`), which matches no place, now says remote work is a
  workplace type and points at `OnSiteOrRemoteFilters.REMOTE` / `--workplace remote`.

### Fixed

- With several locations, the CLI's `📍` lines no longer shift onto the wrong location after a
  skipped one: each section is labelled from its own `BEGIN` event instead of by position.

## [9.0.0] - 2026-11-23

LinkedIn replaced its jobs search page for every account, and 8.x returns no jobs against the new
one. 9.0.0 scrapes the new page. Its search contract is different, so several filters change or
go away.

### Migrating from 8.x

Filters (`linkedin_jobs_scraper.filters`, `QueryFilters`, and the `lijs jobs` flags):

| 8.x | 9.0.0 |
| --- | --- |
| `RelevanceFilters`, `relevance=`, `--relevance` | Removed: LinkedIn ignores the sort order. |
| `SalaryBaseFilters`, `base_salary=`, `--salary` | Removed: LinkedIn ignores the salary filter. |
| `IndustryFilters`, `industry=`, `--industry` | Removed: LinkedIn ignores the industry filter. |
| `JobFunctionFilters`, `job_function=`, `--job-function` | Removed. |
| `BenefitsFilters`, `benefits=`, `--benefits` | Removed. |
| `CommitmentsFilters`, `commitments=`, `--commitments` | Removed. |
| `TypeFilters.TEMPORARY`, `TypeFilters.OTHER` (`--type temporary`, `--type other`) | Removed: the new page has no such employment types. |
| `ExperienceLevelFilters.INTERNSHIP`, `.ASSOCIATE`, `.MID_SENIOR` (`--experience internship`, `associate`, `mid-senior`) | Replaced by LinkedIn's new scale: `ENTRY_LEVEL`, `SENIOR`, `MANAGER`, `DIRECTOR`, `EXECUTIVE`. For internships, use `TypeFilters.INTERNSHIP`. |
| `TypeFilters`, `ExperienceLevelFilters`, `OnSiteOrRemoteFilters` values | New codes, sent together in one `f_SAL` URL parameter instead of `f_JT`, `f_E` and `f_WT`. Code that uses the members by name keeps working. |
| `time`, `easy_apply`, `under_10_applicants`, `company_jobs_url` | Unchanged. |

A removed enum fails on import, a removed `QueryFilters` argument raises `TypeError`, and a
removed CLI flag or value exits with code 2. Keywords are never rewritten to stand in for a
removed filter.

The "In my network" filter is not implemented: how LinkedIn encodes it could not be observed.

Searches:

- **A search needs keywords.** The new page shows a landing page of suggested searches, not
  results, for a search without keywords, so `Query(query='')` (and `lijs jobs` without a query)
  now raises `ValueError`. A company search needs keywords as well.
- **Every search carries a `geoId`.** LinkedIn drops a free-text `location=` parameter, and a
  search without a location inherits the last location the account searched. No location now
  means Worldwide (`92000000`), and a location name is resolved to a `geoId` by the scraper (see
  *Added*). A run leaves the account's remembered location at the last one it searched.

`EventData` fields keep their names; these change meaning or precision:

| Field | 9.0.0 |
| --- | --- |
| `date` | Always approximated from `date_text`, at the precision the relative text gives. |
| `applicant_count` | The text LinkedIn shows, either `'N applicants'` or `'… people clicked apply'`. |
| `salary` | From the job's salary pill. |
| `insights` | The job's other pills (workplace type, employment type and similar tags), without the salary. |
| `benefits` | Only the names on the search result card's benefits pill. A `+N benefit(s)` remainder is dropped, a count-only pill gives `[]`, and a single job always gives `[]`. |
| `apply_link` | Decoded from the external apply link when there is one. Easy Apply jobs never carry one. |

`EventBegin.job_total` (`-1` when unreadable) is replaced by `total` (`None` when unreadable) and
`total_capped` (`True` for LinkedIn's "N+ results", where `total` is a lower bound).

### Added

- `QueryFilters(verified=True)` / `--verified`: only verified jobs (`f_VJ`).
- `QueryFilters(company_id='1441')` / `--company-id`: filter by a company id directly, as an
  alternative to `company_jobs_url` / `--company-jobs-url`.
- Location names are resolved through the location picker of LinkedIn's search page: the name is
  typed in and the `geoId` of LinkedIn's first suggestion is used. The match is logged at `INFO`,
  each name is looked up once per process, and a name with no suggestion is reported and skipped
  while the run's other locations still scrape. A numeric location, including
  `--location 103644278`, is taken as a `geoId`.

### Changed

- Every `EventData` field is read from LinkedIn's new jobs pages, through one detail extractor
  shared by search and `scrape_job` / `lijs job`.
- `scrape_job` / `lijs job` emit `NOT_FOUND` when LinkedIn says the job id is not valid or the
  posting was removed. A page that does not load, including one that stays throttled, is skipped
  without an event.

### Fixed

- `lijs -v` / `-vv` and `LOG_LEVEL` print the library's `INFO` / `DEBUG` logs on stderr. The
  library itself still installs no logging handler.

## [8.0.0] - 2026-10-16

### Changed

- **Breaking:** a chromedriver on `PATH` is no longer used implicitly. Without an explicit path, a
  chromedriver matching the installed Chrome (or `chrome_binary_location`) is resolved through
  Selenium Manager and cached in `~/.cache/selenium`. The first run needs network access to fetch
  the driver.
- To keep using a specific chromedriver (e.g. in Docker images, or a distro `chromium-driver`),
  pass `--chrome-executable-path` on the CLI or `chrome_executable_path=` in `LinkedinScraper`; it
  is used as given, with no version check.
- Requires `selenium>=4.51.0`.
- `lijs login` reports a chromedriver that cannot be obtained as a short error instead of a
  traceback.
- Without an explicit Chrome profile or cookie environment variables, the CLI and the library use
  the default Chrome profile `~/.lijs/chrome-profile` (created by `lijs login` with owner-only
  permissions), so `--chrome-profile` is optional for `lijs login`, `lijs jobs` and `lijs job`.
  A scrape never creates that profile: when it is missing, the run stops with an error asking to
  sign in first.
- The scraper logs, at `INFO` level, which session source each run uses, and the CLI shows it on
  the `session` line of the summary it prints before a run.
- `max_workers` defaults to `1`. The warning about a Chrome profile not being shareable by
  concurrent browsers fires only when more workers are asked for explicitly.
- When no usable session is available, the run emits `INVALID_SESSION` and raises
  `InvalidCookieException`, and `lijs jobs` / `lijs job` exit with code `2`, instead of finishing
  with no results and exit code `0`. That covers a Chrome profile, default or explicit, that is
  missing or empty while no cookie environment variable is set to seed it, refused before any
  browser opens, as well as a profile or cookie that yields no session once the browser is up.
- An explicit `chrome_user_data_dir` is applied also when custom `chrome_options` are passed,
  unless they set their own `--user-data-dir`.
- A failed or interrupted `lijs login` (or `sign_in()`) removes the profile directory it created;
  a directory that already existed is left alone. Ctrl-C during `lijs login` exits with code `130`
  without a traceback.

### Added

- `ChromedriverResolutionException` (in `linkedin_jobs_scraper.exceptions`), raised when a
  matching chromedriver cannot be obtained.
- `--chrome-profile` CLI option for the Chrome profile directory, an alias of
  `--chrome-user-data-dir`.

### Fixed

- Log messages render as plain text instead of Python tuples (e.g.
  `('A Chrome profile cannot be shared ...',)`). Multiple arguments are joined with tabs, and each
  argument is truncated at 1000 characters on its own.
- Log records point at the calling function (`funcName`, `lineno`, `pathname`) instead of
  `utils/logger.py`.

Releases before 8.0.0 are not recorded here; see the
[git history](https://github.com/spinlud/py-linkedin-jobs-scraper/commits/master).
