# Pantry Referral Guide

A cloud web app that helps food pantry volunteers turn a dated pantry directory
into a plain-language referral sheet for a client, using a small open-weight
model served privately through vLLM on AWS.

Final project for CSC/DA/AI 410/510, Fall 2026.

## Proposal

### The user and the problem

The user is a volunteer at a community help desk (a church office, a library
help desk, or a food bank phone line). Someone asks where they can pick up food,
and they can only go at certain times, for example "near 20017, Saturday
morning".

Today the volunteer scans a long directory spreadsheet of pantries, checks each
row's days and hours by hand, and then rewrites the matching rows into
something the client can follow. That is slow while the client waits, easy to
get wrong (a pantry open Saturday *afternoons* looks a lot like one open
Saturday *mornings*), and each volunteer keeps their own copy of the directory,
so copies drift out of date.

### Example walk-through

1. The volunteer signs in with the username and password an administrator
   created for them.
2. They enter a ZIP code or neighborhood (`20017`) and a pickup window
   (`Saturday`, `9:00`–`12:00`).
3. The app queries the pantry directory in the database for pantries in that
   area that are open during that window, and shows the directory's "last
   verified" date.
4. The app sends only those matching rows to the model, which writes a short,
   plain-language referral sheet: which pantry to go to first, when, what to
   bring, and how to get in touch.
5. The app checks the sheet: every phone number and address in it must appear
   in the directory rows. Contact details are always shown straight from the
   database beside the model's text, so a garbled number never reaches the
   client.
6. The volunteer reads the sheet, saves it, and prints it or reads it out. A
   later shift can sign in and reopen the saved sheet.

### Cloud resources and why they matter

| Resource | What it provides | What the user would lose without it |
| --- | --- | --- |
| EC2 instance running the web app (nginx + FastAPI in Docker Compose) | One address every volunteer reaches from any browser | Each volunteer would need the app installed on their own machine |
| PostgreSQL on a private Docker network | One shared, current pantry directory, user accounts, and saved sheets | Copies of the directory drift apart; saved sheets stay on one laptop |
| Second EC2 instance running vLLM on a private address | The model runs on a server with enough memory, reachable only by the app | Volunteers' laptops would need to download and run a model; anyone could call an exposed model port |
| Security groups (chained) | Only the app can reach the model; only nginx is public | The database and model would be one misconfiguration away from the internet |

## Architecture

```mermaid
flowchart LR
    user["Volunteer's browser<br/>(public internet)"]
    subgraph aws["AWS default VPC"]
        subgraph apphost["EC2 pantry-app · sg: port 80 from anywhere"]
            nginx["nginx :80<br/>the only public endpoint"]
            app["FastAPI app :8000<br/>sign-in, search, output check"]
            db[("PostgreSQL :5432<br/>internal Docker network")]
        end
        subgraph modelhost["EC2 pantry-model (m7i-flex.large) · sg: port 8000 from pantry-app only"]
            vllm["vLLM :8000<br/>SmolLM2-135M-Instruct<br/>API key required"]
        end
    end
    user -- "HTTP :80" --> nginx
    nginx -- "proxy, frontend network" --> app
    app -- "SQL, backend network" --> db
    app -- "POST /v1/chat/completions<br/>private IP + API key" --> vllm
```

**What a user can reach:** only `http://<APP_PUBLIC_IP>` (nginx on port 80).
The app container has no published port, PostgreSQL sits on a Docker network
marked `internal` with no published port, and vLLM's port 8000 accepts
connections only from instances in the app's security group.

**One request, "Write a referral sheet":**

1. The browser posts the area, day and pickup window to `/sheets` on nginx,
   which forwards it to the app.
2. The app checks the session cookie against the `sessions` table in
   PostgreSQL. With no valid session, it answers 401 and stops.
3. The app searches the `pantries` and `pantry_hours` tables for pantries open
   in that window near that area.
4. It sends only those facts to vLLM's OpenAI-compatible endpoint on the model
   instance's private IP, with the API key.
5. vLLM returns the note. The app checks its phone numbers and times against
   the directory and records the latency.
6. The app saves the sheet in `referral_sheets` with the user's ID and
   redirects to `/sheets/<id>`. Later reads of that page are filtered by the
   signed-in user's ID.

## Running locally

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env          # then edit the values
uv run init-db                # creates tables
uv run create-admin           # one-time: prompts for the admin username and password
uv run import-pantries        # downloads the current pantry directory
uv run serve                  # http://localhost:8000
uv run pytest                 # tests
```

Without `DATABASE_URL` set, the app uses a local SQLite file so you can try it
without Postgres. The deployed system uses PostgreSQL.

Writing a referral sheet needs a running vLLM server at `VLLM_BASE_URL`.
Searching works without one. To try the app without internet access, load the
made-up test directory instead: `uv run import-pantries --file tests/data/sample_get_help.json`.

## Pantry data

The directory comes from the data behind the
[Capital Area Food Bank's Get Help map](https://www.capitalareafoodbank.org/find-food-assistance/),
which the food bank publishes as a public ArcGIS feature layer. It lists each
partner pantry's address, phone, and, for each weekday, its distribution hours,
frequency (such as "2nd and 4th of the Month"), and requirements.
`uv run import-pantries` downloads it and replaces the directory in one
transaction. The data is pulled at deploy time rather than stored in this
repository, and every page shows when it was pulled. Hours change, so sheets
tell the client to call ahead.

The search itself (area, distance, day, time, next dates) is done in code
against the database. The model only writes the matching facts up in plain
language, and the app checks its phone numbers and times against the
directory before the sheet is shown.

## Deployment

**[deploy/DEPLOY.md](deploy/DEPLOY.md)** has the full step-by-step guide:
security groups, both EC2 instances, the deployment checks, and shutting
everything down. In short:

1. **Model instance** (m7i-flex.large, security group allows port 8000 only
   from the app's security group):
   ```bash
   export VLLM_API_KEY="$(openssl rand -hex 24)"
   ./deploy/model/run-vllm.sh
   ```
2. **App instance**: clone the repo, then `cp .env.example .env` and set:

   | Setting | Value |
   | --- | --- |
   | `POSTGRES_PASSWORD` | `<DB_PASSWORD>` (letters and digits) |
   | `VLLM_BASE_URL` | `http://<MODEL_PRIVATE_IP>:8000/v1` |
   | `VLLM_API_KEY` | `<VLLM_API_KEY>`, the same key as step 1 |

   ```bash
   docker compose up -d --build
   ```
3. **Initial admin account** (one time, prompts for username and password):
   ```bash
   docker compose exec app create-admin
   ```
4. **Pantry directory**:
   ```bash
   docker compose exec app import-pantries
   ```
5. **Run the workflow** at `http://<APP_PUBLIC_IP>`: the admin creates a
   regular account under **Manage accounts**; that user searches, writes a
   referral sheet, and finds it later under **My sheets**.
6. **Shut down**: stop both instances between sessions; terminate them and
   delete the security groups and key pair when done (DEPLOY.md, Part 7).

## Deployment checks and measurement

_To be filled in from the deployed system (DEPLOY.md, Parts 4–6)._

| # | Check | Result |
| --- | --- | --- |
| 1 | Admin creates a regular account |Pass. Signed in as admin, created volunteer1 under Manage accounts; it appeared in the list with role user. |
| 2 | Regular user signs in from a separate browser session | Pass. Signed in as volunteer1 in a private window(incognito) while the admin stayed signed in in the normal window.|
| 3 | Regular user generates and saves a sheet | Pass. Searched 20782, Saturday 09:00–12:00: 4 pantries. Wrote a sheet in 10 s; saved as /sheets/3|
| 4 | After logout, new input requires login (`POST /sheets` → 401) | Pass. After logout, search http://44.223.21.238/search?area=20782&day=5&start=09:00&end=12:00 redirected to login(http://44.223.21.238/login). Additionally, a curl curl -i -X POST http://44.223.21.238/sheets -d "area=20747&day=5&start=09:00&end=12:00" returned a 401l {"detail":"Sign in required"}% result.|
| 5 | Application restarted (`docker compose restart app`) | Pass. Ran `docker compose restart app`; `docker compose ps` showed the app running.  |
| 6 | Regular user signs in again and retrieves the saved sheet |Pass. Signed in as `volunteer1`. My sheets listed the sheet from check 3 with the same text.|
| 7 | Regular user's account creation is denied (403) and no account is created | Pass. Account creation is denied.|
| 8 | Admin deletes the regular user | Pass. Deleted user `volunteer1` from manage accounts.|
| 9 | Deleted user's existing session and fresh login both fail | Pass. Refreshing `.../sheets/3` in the user's window redirected to `/login`; signing in with the old password showed "Invalid username or password."|
| 10 | Database and vLLM unreachable from the internet | Pass. A curl |Pass. Both curl 23.20.163.39:5000 and curl 44.223.21.238:5432 requests timed out. Docker compose ps only shows nginx only publishing a port 80.|
**Request trace:** _app log line and matching vLLM log line._

**Measurement:** _output of `docker compose exec app latency-report`, with the
model name and what was measured._

**Design decision with evidence:** _to be written from the measurements._

## AI use

This project was built with help from Claude (Anthropic). Claude drafted the
code, tests, and documentation from the course lectures and the project
specification; I reviewed, ran, deployed, and tested it. Commits that Claude
helped write carry a `Co-Authored-By` line.
