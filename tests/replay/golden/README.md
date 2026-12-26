# Golden logs

Three sessions with the scripted model, as `singletree export` writes them. `test_golden.py`
runs the engine over each with `singletree replay` and fails at the first event that does not
come out as it was recorded: that is what a change would do to the sessions users have stored.

| log | holds |
|---|---|
| `plain-answer` | one question and its answer, in the `native` protocol |
| `approval-and-checks` | a write that is allowed and passes its completion check, then a command that is denied and a check that fails until its rounds are used up |
| `fork` | a fork from the middle of a run, which is closed first, and then goes its own way |

## When the test fails

Read what it says about the first event that differs.

- **A digest of the request changed.** The model is now sent something else: the system prompt, a
  tool description or the way the history is written. Record again if that was the aim of your
  change.
- **Another event, or other fields.** `fold` or `decide` now does something else with a log that
  exists. This is usually a bug: a stored session would go on differently from where it stood.
  When it is what you want, record again in the same commit and say in its message what changes
  for past sessions.

Never record again only to make the test pass.

`tests/e2e/test_golden_sessions.py` plays the same sessions afresh and compares the types of
their events with the logs. When that fails and `test_golden.py` does not, new sessions take
another course than old ones did.

## Recording

From the root of the repository, all of them or by name:

```sh
PYTHONPATH=tests uv run python -m e2e.record_golden
PYTHONPATH=tests uv run python -m e2e.record_golden fork
```

Where you cannot run them, take the log from CI: `tests/e2e/test_golden_sessions.py` prints it
when the one that is kept is out of date.

To add one, write a function that plays the session in `tests/e2e/record_golden.py`, add it to
`SESSIONS`, run the command with its name, and add the name to `NAMES` in `test_golden.py` with
a line on what the log must hold. Ids and times differ in every recording; replay does not
compare the times and takes the ids from the log.
