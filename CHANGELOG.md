# Changes

Versions follow [PEP 440](https://peps.python.org/pep-0440/). In a beta the form of the database can still change; a new version then changes it by itself and keeps
a copy of the old one with the backups.

## 2.0.0b2 (2026-12-25)

- `memdepot setup --web` does the setup in the browser, one step after the other, and goes on where you left it. `memdepot web` opens a page for
  looking through the memories, saving, forgetting, the trash, backups and settings. Both are there only while the command runs, on this computer only.
- The page has been gone through in Chrome, on Linux, macOS and Windows. In Firefox, Safari and Edge we have only seen that it opens. WSL has not been tried.
- `memdepot setup --database FILE` changes the setting only after the server has opened that file, and says why when it cannot.
- A server and tools of 2.0.0b1 go on working with this version. The page needs the server of this version and starts it.
- Web UI fixes from the second review: external checker never applies a different address or model than shown in the notice and preserves the typed key while refreshing the plan; setup step 4 keeps an active external checker on by default; error and stale-plan notices stay visible after reload; typing keeps the session alive and unsaved memory drafts ask before closing; dialog focus stays trapped; tool output strips terminal colour codes.

## 2.0.0b1 (2026-12-24)

The first public version. Version 1 was never published.

- One memory for Claude Code and Codex, in one SQLite file on your computer: `setup`, `doctor`, `status`, `search`, `show`, `save`, `forget`,
  `unforget`, `purge`, `restore`, `export`, `disconnect`, `stop`. The tools can search, save and read.
- Search by words and dates, in Korean, Japanese, Chinese and languages written with a to z, and by meaning with a local model that `setup` offers.
- A decision has versions: the newest one counts, the older ones can be looked up, and `--as-of` answers as it was on a day.
- Optional and off by default: a model outside reads what a search has found, puts it in a better order and says whether the answer is there.
  It needs a key and costs money, and pieces of memories go out.
- A trash for 30 days, a backup on every day of use, and a way back to each of them.
- Known passwords and tokens are cut out before a memory is saved.
- Tested on Linux, macOS (Apple processors) and Windows. What we know does not work, or have not tried, is in the README under "Known limits".
