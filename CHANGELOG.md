# Changes

Versions follow [PEP 440](https://peps.python.org/pep-0440/). In a beta the form of the database can still change; a new version then changes it by itself and keeps
a copy of the old one with the backups.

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
