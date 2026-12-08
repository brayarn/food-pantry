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

_Coming with the deployment step: a sketch tracing a request from the browser
through nginx and FastAPI to vLLM and PostgreSQL._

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

_Coming: deploying vLLM, configuring the app, setting up the admin account,
and shutting down resources that incur charges._

## Deployment checks and measurement

_Coming after deployment._

## AI use

This project was built with help from Claude (Anthropic). Claude drafted the
code, tests, and documentation from the course lectures and the project
specification; I reviewed, ran, deployed, and tested it. Commits that Claude
helped write carry a `Co-Authored-By` line.
