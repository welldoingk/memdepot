# Security

## Reporting a problem

Please do not write about a security problem in a public issue. Use **Security → Report a vulnerability** on
[the page of this repository](https://github.com/welldoingk/memdepot/security/advisories/new). Only the maintainers see it there.

What helps: the output of `memdepot --version`, your system, what you did, what happened and what should have happened. Use made-up memories. Please send no
database, no `check.key` and no log with something of yours in it.

This is a small project, looked after by few people in their free time. There is no promise about how fast an answer comes, and no reward.

## Versions that get fixes

Only the newest one. While it is a beta, a fix is a new beta.

## What memdepot protects, and how

- **The files** (database, backups, settings, the key for the check of results) can be opened by your user only: by file modes on Linux
  and macOS, by an access list on Windows.
- **The server** of the memories has no network port. It listens on a Unix socket or a Windows named pipe that belongs to your user, and both sides have
  to prove that they know a secret that lies in a file of your user.
- **The page in the browser** is there only while `memdepot web` or `memdepot setup --web` runs, on `127.0.0.1` and a port that changes. The address
  in the terminal works once; after that a cookie lets in one browser. Whoever has neither gets the same empty answer to everything. Other web
  pages cannot use it (host and origin are checked), the text of a memory is never run, and on Linux a program of another user is turned away
  even with the right address. It ends after 15 minutes without use.
- **Going out:** nothing does, except what [the table in the README](README.md#what-leaves-this-computer-and-when) lists. The check of results by
  a model outside is off until you turn it on, for this folder and with a key.
- **What is downloaded:** only the files of the local models, after a yes. Each is pinned to a revision and to its SHA-256.
- **Passwords and tokens** in a form that the filter knows are replaced by a mark before a memory is saved.
- **An AI tool** can search, save and read. It cannot delete, restore, export or change a setting.

A way around one of these is what we want to hear about.

## What it does not protect against

- **Programs that run as your user.** They can open the same files as you, and use the server. Extensions of your browser can read the page.
- **Whoever has the disk.** The database, the backups and `check.key` are not encrypted.
- **Secrets in a form the filter does not know.** They are saved as they are, and go out with a search when the check of results is on.
- **Text in a memory that gives orders** to your AI tool, or to the model that checks results. The tools are told that memories are notes and
  not instructions; that is not a full protection. What we have measured is in [Known limits](README.md#known-limits). Something that gets
  more than a wrong answer out of it, say a file that is read or a command that is run by memdepot, is a problem to report.
- **The other side:** what your AI tool's model provider, and the company that checks results, do with the text they get.
