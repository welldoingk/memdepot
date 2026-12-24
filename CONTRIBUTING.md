# Contributing

Reports of what does not work are the most useful thing at the moment, above all from Windows and macOS, and from people whose memories are
not like ours. Security problems go another way: [SECURITY.md](SECURITY.md).

## A report

[Open an issue](https://github.com/welldoingk/memdepot/issues) with the output of `memdepot --version` and `memdepot doctor`, your system, and which AI tool you use.
**Look through what you paste.** `doctor` shows paths with your user name in them, and `search` shows your memories.

"It did not find X" helps as well. Please make up a memory and a question that show the same thing.

## A change

For something larger, open an issue first, so that no work is lost.

You need [uv](https://docs.astral.sh/uv/). Then:

```sh
uv run ruff check src tests scripts
uv run pytest -n 8
```

That runs on SQLite and needs no model, no key and no network. Two parts are skipped unless you ask for them:

```sh
memdepot setup --model all --home /tmp/models-for-tests          # 587 MB and a second, smaller model. Say no to connecting a tool
MEMDEPOT_TEST_MODELS=/tmp/models-for-tests/models uv run pytest tests/test_models.py tests/test_nothing_goes_out.py

docker run -d --rm --name memdepot-test -p 127.0.0.1:5433:5432 -e POSTGRES_HOST_AUTH_METHOD=trust pgvector/pgvector:pg17
MEMDEPOT_TEST_POSTGRES=postgresql://postgres@127.0.0.1:5433/postgres uv run pytest -n 8 --need-postgres
```

A pull request runs the code check, installs the wheel and runs the tests on Linux. The tests on macOS and Windows, with the models, are
started by hand, before a release at the latest.

What we look at:

- **A test that fails without the change.** For what happens to saved memories (deleting, restoring, two programs at once) also
  `uv run python scripts/mutations.py`: it puts mistakes into the code and sees whether the random histories notice.
- **Nothing goes out that did not before.** `tests/test_nothing_goes_out.py` looks at every connection. A new one needs a yes of the person, off by default.
- **The wording and the limits of the check of results** (`checker.py`) have been measured together with one model. Whoever changes one of them
  measures again, with other questions than the ones that were looked at while changing.
- **Made-up data only.** No memories, paths, addresses or keys of a real person. A value that has to look like a key is put together from
  parts in the test.
- **Both READMEs** say the same. A test compares the commands in them.
- As few dependencies as possible: every one is on the computer of everybody who installs this.

Your contribution is under the [MIT license](LICENSE), like the rest.
