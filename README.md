# HomeQ Daily Runner

Automated apartment interest applications on HomeQ for busy people in a tough Swedish rental market.

> Unofficial. Not affiliated with HomeQ. Use on your own account at your own risk.

## Why this exists
- Finding a rental in Sweden (for example, Gothenburg / Göteborg) is slow and stressful.
- Low queue points (often just a few points) means weak odds on pure queue listings.
- Manually checking and applying every day costs time and emotional energy.
- Automation applies consistently within your rules so you do not rely on luck and willpower alone.
- Philosophy: the bot handles repetitive applications; the human reviews Mina ansökningar and withdraws bad fits.
- It is not a guarantee of a contract, but a force multiplier when competition is high.

## What it does
- Fetches HomeQ listings.
- Filters listings by your local rules (for example, area zones around Göteborg/Mölndal, max rent, min sqm).
- Supports dry-run and live `intresseanmälan` submissions.
- Applies with HomeQ-style cap: max 5 active applications per run.
- Optional Windows Task Scheduler setup (for example, daily at 12:00 when user is logged on).
- Writes local logs/state for review (not intended for git).

## What it does not do
- Does not guarantee you get the apartment.
- Does not bypass landlord queue points or HomeQ rules.
- Does not keep you permanently logged in by magic; it needs a valid local session token you provide.
- Not affiliated with HomeQ.

## Requirements
- Windows
- Python 3
- HomeQ account
- Valid local session token file (never commit it)

## Setup
1. Copy/clone project files into a working folder.
2. Install Python 3 on Windows.
3. Edit `homeq_runner_config.json` (or copy it first, then edit).
4. Create a local session token file (UTF-8 without BOM), e.g. `homeq_token.txt` next to the project (or your chosen path).
   - Never commit the token file.
5. Run dry-run:
   - `powershell -ExecutionPolicy Bypass -File .\start_homeq_runner.ps1 -Top 5 -DryRun`
6. Run live (authorized):
   - `powershell -ExecutionPolicy Bypass -File .\start_homeq_runner.ps1 -Top 5`
7. Optional: install the Task Scheduler task `HomeQDailyRunner`.

## Configuration
Main config keys are in `homeq_runner_config.json`:
- `filters.max_rent`: upper rent bound.
- `filters.min_area`: minimum area requirement.
- `preferred_areas` and `exclude_neighborhood_keywords`: your area/zone rules.
- `max_active_applications`: hard cap of applications per run.
- `application_delay_seconds`: delay between live applications.
- `output.top_n`: number of candidates shown.
- `scheduler`: task metadata used by `install_homeq_daily_task.ps1`.

Copy `homeq_runner_config.json` to your own config path before changing values.

## Authentication
- Script expects a local HomeQ session token file.
- The token file must be UTF-8 without BOM.
- Token is secret: keep it in `.gitignore` and never upload it.
- If token is expired, you will get `AUTH_RELOGIN_REQUIRED` and need to refresh the local token source, then rerun.
- Use your own logged-in HomeQ session token stored locally.

## Daily workflow (human)
1. Keep PC on and Windows logged on at schedule time, or run manually.
2. Check Mina ansökningar.
3. Withdraw listings you do not want (frees slots).
4. Let the runner apply within your filters.
5. Repeat daily.

## Limitations and risks
- Unofficial. Use at your own risk. Authors are not responsible if HomeQ changes APIs/UI or restricts automation on an account.
- Respect HomeQ limits and terms; use only on your account.
- Queue-based listings still need points; the bot only submits interest.
- Battery/logon task settings may skip runs.

## Project files
- `homeq_daily_notifier.py` - core pipeline: fetch, filter, score, dry-run display, apply.
- `start_homeq_runner.ps1` - thin PowerShell wrapper to run the notifier.
- `homeq_runner_config.json` - all runtime filters and behavior settings.
- `install_homeq_daily_task.ps1` - helper for Task Scheduler registration.
- `README.md` - this documentation.

## License
MIT License (see LICENSE file).
