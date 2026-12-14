# Pantry Referral Guide

A cloud web app that helps food pantry volunteers turn a dated pantry directory
into a plain-language referral sheet for a client, using a small open-weight
model served privately through vLLM on AWS.

Final project for CSC 510, Fall 2026.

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
   Optionally, the volunteer ticks what the client needs: home delivery, walk-up, prepared meals (no kitchen to cook in), or no appointment. These come from structured fields in the food bank's data; a pantry whose entry leaves a field blank is shown separately as "may fit, call to check" rather than hidden.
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
            vllm["vLLM :8000<br/>Qwen2.5-0.5B-Instruct<br/>API key required"]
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
6. The app stores the note as a draft in `sheet_drafts` with the user's ID
   and shows it for review: the note in an editable box, the problems the
   check found, and the directory's details. Nothing is saved yet.
7. The volunteer fixes the note and clicks **Save sheet**. The app re-checks
   the edited text (if problems remain, the volunteer must confirm they
   checked them), saves it in `referral_sheets`, and links the draft so the
   model's original wording is kept. Later reads of `/sheets/<id>` are
   filtered by the signed-in user's ID.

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

### Deployment checks

Run on the deployed system following [deploy/DEPLOY.md](deploy/DEPLOY.md),
Part 4, with two browser sessions: the admin in a normal window and the
regular user `volunteer1` in a private window. Check 3 was repeated on
2026-12-14 after review-before-save was added.

| # | Check | Result |
| --- | --- | --- |
| 1 | Admin creates a regular account | Pass. The admin created `volunteer1` under Manage accounts; it was listed with role `user`. |
| 2 | Regular user signs in from a separate browser session | Pass. `volunteer1` signed in from a private window while the admin stayed signed in. |
| 3 | Regular user generates and saves a result | Pass. Search for 20747, Saturday 9:00 AM to 12:00 PM; the model's note opened as a draft, was reviewed, and saved under My sheets. |
| 4 | After logout, new input requires login | Pass. After Log out, the search page redirected to `/login`, and `curl -X POST /sheets` returned `401 {"detail":"Sign in required"}`. |
| 5 | Application restarted | Pass. `docker compose restart app`; the app came back up. |
| 6 | Regular user signs in again and retrieves the saved result | Pass. After signing in again, the sheet from check 3 was listed under My sheets and opened with the same text. |
| 7 | Regular user cannot create accounts | Pass. As `volunteer1`, `/admin/users` returned `403 {"detail":"Admins only"}`, a direct `POST /admin/users` with that user's session cookie returned `403`, and no new account appeared in the admin's list. |
| 8 | Admin deletes the regular user | Pass. The admin deleted `volunteer1`. |
| 9 | Deleted user's existing session and fresh login both fail | Pass. Refreshing the sheet in the user's window redirected to `/login`; signing in with the old password showed "Invalid username or password." |
| 10 | Database and vLLM unreachable from the internet | Pass. From outside AWS, port 8000 on the model instance and port 5432 on the app instance did not answer; `docker compose ps` showed only nginx publishing a port (80). |

### Request trace

One "Write a referral sheet" request on 2026-12-14, followed through both
instances. The app logged the reply (log times are UTC, so 11:28 AM Eastern):

```
app-1  | 2026-12-14 16:28:38,070 INFO app.llm: vLLM reply in 34287 ms, 160 completion tokens, finish_reason=stop
```

vLLM, on the model instance, logged the request arriving:

```
INFO:     172.31.28.207:39614 - "POST /v1/chat/completions HTTP/1.1" 200 OK
```

`172.31.28.207` is the app instance's private IP (`hostname -I` on the app
instance), so the request travelled from the app container to vLLM over the
VPC's private network, carrying the API key, and vLLM answered `200 OK`.

**Measurement.** Model: `Qwen/Qwen2.5-0.5B-Instruct`, float32, served by vLLM
0.35 (CPU image) on an m7i-flex.large (2 vCPUs, 8 GB, no GPU). The app measures
latency from sending the chat request to receiving the full reply, so it
excludes the database search and page rendering. This request took **34.3 s**
for 160 tokens, about **4.7 tokens per second**, and the model stopped on its
own (`finish_reason=stop`) before the 250-token limit. Over 10 fixed searches
(the comparison below), the median was 33.2 s.

### Load test: many requests at once

`docker compose exec app load-test`, run from the app instance on 2026-12-14
for each model. Each level sends that many copies of the real prompt for
20747, Saturday 9:00 AM to 12:00 PM (5 pantries) to vLLM at the same moment;
max_tokens = 250; one round per level.

**Qwen2.5-0.5B-Instruct** (the deployed model, 1 GB KV cache):

| Simultaneous requests | Succeeded | Median latency (s) | p90 latency (s) | Slowest (s) | Server tokens/s | Sheets per minute |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1/1 | 32.6 | 32.6 | 32.6 | 4.9 | 1.8 |
| 5 | 5/5 | 37.7 | 52.8 | 52.8 | 15.7 | 5.7 |
| 10 | 10/10 | 46.5 | 48.5 | 48.5 | 31.1 | 12.4 |
| 20 | 20/20 | 67.9 | 70.9 | 77.6 | 40.7 | 15.5 |

**SmolLM2-135M-Instruct** (Lecture 12's model, 2 GB KV cache), for comparison:

| Simultaneous requests | Succeeded | Median latency (s) | p90 latency (s) | Slowest (s) | Server tokens/s | Sheets per minute |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1/1 | 16.9 | 16.9 | 16.9 | 14.8 | 3.6 |
| 5 | 5/5 | 21.3 | 21.3 | 21.3 | 58.7 | 14.1 |
| 10 | 10/10 | 28.1 | 28.1 | 28.1 | 85.9 | 21.4 |
| 20 | 20/20 | 41.8 | 41.8 | 41.8 | 117.0 | 28.7 |

Every SmolLM2 reply ran to the 250-token limit (tokens/s × seconds = 250 per
request at every level), so all requests in a level finished together. Qwen's
replies stop when the note is done, so their lengths, and finishing times,
vary.

### Model comparison

`evaluate-model` sent the same 10 real searches (the ZIP code and weekday
pairs with the most distribution slots) through each model, one at a time,
and `compare-models --recheck` judged every run with the same output check.
"Qwen prompt v1–v3" are three versions of the prompt; the app uses v3. Prompt
v3 was evaluated after a directory refresh reordered the searches; 9 of its
10 searches are the same as the other runs (it has 20010 Wednesday instead of
20010 Tuesday).

| | SmolLM2 | Qwen prompt v1 | Qwen prompt v2 | Qwen prompt v3 |
| --- | ---: | ---: | ---: | ---: |
| Cases completed | 10/10 | 10/10 | 10/10 | 10/10 |
| Median time per sheet (s) | 17.9 | 40.8 | 52.8 | 33.2 |
| Median tokens per sheet | 250 | 188 | 244 | 152 |
| Median words per sheet | 110 | 128 | 130 | 85 |
| Cut off by max_tokens | 10/10 (100%) | 3/10 (30%) | 3/10 (30%) | 1/10 (10%) |
| Flagged by the output check | 8/10 (80%) | 6/10 (60%) | 5/10 (50%) | 6/10 (60%) |
| ... phone number not in directory | 1/10 (10%) | 0/10 (0%) | 0/10 (0%) | 0/10 (0%) |
| ... time not in listed hours | 0/10 (0%) | 0/10 (0%) | 0/10 (0%) | 0/10 (0%) |
| ... names none of the pantries | 2/10 (20%) | 1/10 (10%) | 0/10 (0%) | 0/10 (0%) |
| ... repeats the prompt instead of a note | 8/10 (80%) | 0/10 (0%) | 0/10 (0%) | 0/10 (0%) |
| ... copies the worked example | 0/10 (0%) | 0/10 (0%) | 0/10 (0%) | 0/10 (0%) |
| ... leaves a [placeholder] | 0/10 (0%) | 5/10 (50%) | 1/10 (10%) | 1/10 (10%) |
| ... claims a weekly schedule that isn't | 0/10 (0%) | 4/10 (40%) | 4/10 (40%) | 2/10 (20%) |
| ... claims an appointment that isn't required | 0/10 (0%) | 2/10 (20%) | 0/10 (0%) | 4/10 (40%) |

What the sheets themselves showed:

- **SmolLM2** does not write a note. It copies the prompt's fact list back
  until the token limit cuts it off. It is fast because it never does the task.
- **Qwen, prompt v1** (rules only) writes a friendly letter with
  `[Client's Name]` placeholders and invented details ("just a block away",
  "bring toiletries"), and says "every Wednesday" for a pantry open on the 2nd
  and 4th Wednesdays.
- **Qwen, prompt v2** (longer, stricter rules) was slower and worse: it
  answered "Sure! Here's how I would phrase those notes:" and wrote invented
  client-volunteer dialogues. Its 50% flagged rate understates this, because
  no rule checks for a dialogue.
- **Qwen, prompt v3** (one worked example before the request) writes short,
  direct notes in the right format and is the fastest Qwen version. But it
  copies the example's content as well as its format: "you need an
  appointment" and "bring your photo ID" came from the example, which is why
  false appointment claims rose to 40%.

### Design decisions with evidence

**If twenty times as many requests arrived at once, the vLLM server would
limit throughput first.** The database search and page rendering take
milliseconds; one note takes about 33 seconds on the model instance's 2 vCPUs.
The load test shows what 20 simultaneous requests do. vLLM batches requests
that arrive together, so going from 1 to 20 at once raised the median wait only
2.1x (32.6 s to 67.9 s) while total output rose 8.3x (4.9 to 40.7 tokens/s),
and all 20 succeeded. But the gains shrink at each step (3.2x from 1 to 5,
2.0x from 5 to 10, 1.3x from 10 to 20) as the CPU saturates, and between 10
and 20 requests each extra request added about 2.1 s to the median wait. If
that trend continued (an extrapolation, not measured), somewhere around 40
simultaneous requests the slowest replies would pass the app's 120-second
limit for the model, and those volunteers would see "The model server is not
responding." 
**The app now caps the load instead of letting it reach that point.** At most
`VLLM_MAX_CONCURRENT` (20) notes are written at once, the level the load test
showed vLLM handles; further requests wait up to `VLLM_QUEUE_WAIT_SECONDS`
(60 s) for a slot, then get "The model is busy, try again in a minute" with
the search results still on screen. 60 s of waiting plus the slowest 20-request
reply stays under nginx's 180 s timeout. The same load test sent 30 requests at
once through the limit:

| Simultaneous requests | Succeeded | Turned away (busy) | Median latency (s) | p90 latency (s) | Slowest (s) | Server tokens/s | Sheets per minute |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 30 | 20/30 | 10 | 72.1 | 75.2 | 86.3 | 35.9 | 13.9 |

All 20 admitted requests succeeded at about the speed of the earlier
20-request test (median 72.1 s vs 67.9 s), and the other 10 were told the
model was busy after exactly 60 s; none failed or timed out. Because all 30
arrived at the same instant, no slot freed up within the 60 s wait. When
volunteers' requests arrive spread out, a waiting request takes the next slot
that frees up, which is what the wait is for. A shorter wait would answer a
burst faster but turn more people away in normal use.

Beyond one model instance, the next steps are more model instances behind a
load balancer (each m7i-flex.large handled about 15 notes per minute at 20
simultaneous requests) or a GPU instance. The limit is per app process; with
more than one app process, it would need a shared counter, for example in
PostgreSQL.
**Choosing Qwen cost throughput, and it was worth it.** At 20 simultaneous
requests SmolLM2 produced 28.7 sheets per minute against Qwen's 15.5, and
needed far less memory (Qwen's weights alone take 2.99 GiB as float32).
But SmolLM2's sheets were copies of the prompt that no client could use, so its
speed bought nothing.

**Every note is reviewed by a person before it is saved.** No prompt brought
any Qwen version below half its sheets flagged, and the flags cover only what
can be checked against the directory: invented distances and items to bring
pass unnoticed. So the app keeps the model's role small and checked: the
search, distances, and next dates are computed from the database; the model
only writes them up; the output check flags phone numbers, times, schedules,
appointments, placeholders, and missing pantry names; and the note opens as a
draft that the volunteer must review, and can edit, before saving. A note with
unresolved problems saves only after the volunteer ticks a box confirming they
checked them, and the saved sheet keeps the model's original wording beside
the reviewed text. The pantry details on every sheet come straight from the
database, never from the model.

### Problems found and fixed

| Problem | Evidence | Fix |
| --- | --- | --- |
| vLLM crashed at startup with Lecture 12's command | "Engine core initialization failed" with 5.9 GB of RAM free; Docker gives containers 64 MB of shared memory by default | `--shm-size=4g`, a capped KV cache, and `--max-model-len 2048` in `run-vllm.sh` |
| Qwen would not start with a 2 GB KV cache | "Available memory ... (1.99/7.59 GiB) ... less than requested memory for kv (2.0 GiB)" | 1 GB KV cache, which still held 20 simultaneous requests |
| SmolLM2 ignored the length request | Every reply hit the 250-token limit in the load test | Model comparison; switched to Qwen |
| Prompt rules alone did not stop invented details | Prompt v2 was slower and wrote dialogues | Prompt v3 with one worked example |
| The importer listed some slots twice | A prompt showed the same Thursday 9-3 slot twice, one copy without a frequency | Merge repeated slots, keeping the copy with a frequency |
| The output check missed or misjudged claims | "don't" with a curly apostrophe counted as an appointment claim; a pantry's hours given to another pantry passed | Normalize apostrophes and markdown, tie claims to the pantry named in the sentence |
| Flagged notes were saved anyway | 6 of 10 prompt v3 sheets flagged | Review-before-save |
| Past about 40 simultaneous requests, replies would time out (extrapolated) | Each extra request slowed every reply by about 2 s in the load test | Request limit: 20 at once, wait up to 60 s, then a clear "busy" message; 30 at once gave 20 served, 10 turned away, 0 failed |

### Limitations

- The model runs on a CPU, so each note takes about half a minute.
- The output check cannot catch every invented detail, which is why a person
  reviews each note.
- The site is served over HTTP, not HTTPS, so passwords cross the network
  unencrypted. A real deployment would add a domain name and a TLS certificate
  in nginx and set `COOKIE_SECURE=true`.
- The pantry directory is only as current as its last import; every page
  shows the pull date and tells the client to call ahead.
- Dietary, cultural, and allergy matching are not offered: the food bank's data has no such fields (1 of 610 distribution slots mentions halal, none kosher), and suggesting a pantry is safe for an allergy could put a client at risk. Every sheet tells the client to raise allergies with the pantry instead.
## AI use

This project was built with help from Claude (Anthropic). Claude drafted the
code, tests, and documentation from the course lectures and the project
specification; I reviewed, ran, deployed, and tested it. Commits that Claude
helped write carry a `Co-Authored-By` line.
