# PROTOTYPE, throwaway: page scripts in Patchright's isolated world

Never merged. It answers the question of [Port the waits and page scripts](https://github.com/spinlud/py-linkedin-jobs-scraper/issues/152): do the package's page scripts need page globals, and how does polling behave without `page_load_strategy='none'`?

Offline only: a local server on 127.0.0.1 and a throwaway profile, Patchright 1.64.4, Chrome 158, headless.

- `iso_spike.py` runs three modes: `raw`, `flag` (`--user-agent`), and `flag+cdp` (the flag plus `Network.setUserAgentOverride`). Its output is in `iso_spike.out.json`.
- `iso_nav.py` covers the Chrome error page after a 429, and how long `evaluate` blocks during a navigation. Its output is in `iso_nav.out.txt`.

Run either one with a Python environment that has `patchright` installed.
