# House rules for agents working on the drone simulator

Read this before changing anything. It is short on purpose.

## Run it

- Start everything: `./start_all.sh` (about a minute; `DRONES=2 ./start_all.sh` for more drones). Stop: `./stop_all.sh`.
- Cockpit: http://localhost:8091. Command view: http://localhost:8091/command.
- Python is `.venv/bin/python`. Never install into the system Python.

## Prove it

A task is done only when `./verify.sh` passes, and for anything a person sees on a page, `./verify.sh --live` too.

- `./verify.sh` runs the tests (`.venv/bin/python -m unittest discover tests`) and the lint (`uvx ruff check .`).
- `./verify.sh --live` also opens the cockpit and the command view in a real browser against the running simulator,
  fails on page errors and on requests that fail or repeat without end, and saves screenshots to `proof/<time>/`.
- Say what you verified and what you did not. "Done" without a passing run is not done.

## Rules

1. One task, one branch. Do not edit files outside your task; `command.js` and `steer.py` are shared, so keep changes
   there small and say so in the commit.
2. Every bug fix comes with a test that fails without the fix. A mistake that has happened twice becomes a check.
3. Dashboards show real data only: live services or real telemetry. Where there is no source, show "no data".
   Never a made-up number.
4. Never commit or push `eye_stream.py`, `certs/`, keys, logs, `flights/`, `finds/`, or anything `.gitignore` lists.
   Do not weaken `.gitignore`.
5. Never push, merge to `main` or publish. Stop and report; the person decides.
6. Tests never write to real files of a live session (the audit log, fleet count, finds). Use a temp folder.
7. Comments say why, in one line, in the style of the file. Delete a comment that has stopped being true.
8. Lint: `uvx ruff check .` must stay clean. Line length is 200.

## Where things are

`README.md` lists every file. `HARDWARE.md` is the path to a real drone, `ENROLL.md` the phone sign-up,
`TRAINING.md` the exercises.
