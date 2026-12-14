# Deploying the Pantry Referral Guide on AWS

This guide sets up two EC2 instances:

| Instance | Runs | Reachable from the internet |
| --- | --- | --- |
| `pantry-app` | nginx, the FastAPI app, PostgreSQL (Docker Compose) | Port 80 only (nginx) |
| `pantry-model` (m7i-flex.large) | vLLM serving Qwen2.5-0.5B-Instruct | No: port 8000 only from `pantry-app` |

Placeholders look like `<THIS>`. Replace them with your own values, and never
commit the real ones. Commands run in your laptop's terminal unless a step
says to run them on an instance.

Budget about two hours the first time. Most of it is waiting for downloads.

---

## Part 0. Before you start

1. Sign in to the AWS console and pick one region in the top-right corner (for
   example **US East (N. Virginia) us-east-1**). Create everything in that
   region.
2. Create a key pair: **EC2 → Key Pairs → Create key pair**. Name it
   `pantry-key`, type RSA, format `.pem`. Your browser downloads
   `pantry-key.pem`. Move it somewhere safe, then on Mac/Linux:
   ```bash
   chmod 400 ~/Downloads/pantry-key.pem
   ```
3. If your GitHub repository is private, add Dr. Kelley as a collaborator
   (GitHub username `RichardKelley`): **Settings → Collaborators → Add people**.

## Part 1. Security groups

Go to **EC2 → Security Groups → Create security group**. Leave the VPC as the
default. Create these two, in this order.

**`pantry-app-sg`** (description: "Pantry app: web from anywhere")

| Type | Port | Source |
| --- | --- | --- |
| HTTP | 80 | Anywhere-IPv4 (`0.0.0.0/0`) |
| SSH | 22 | My IP |

**`pantry-model-sg`** (description: "vLLM: only from the app")

| Type | Port | Source |
| --- | --- | --- |
| Custom TCP | 8000 | Custom → start typing `pantry-app-sg` and pick it (an `sg-…` ID) |
| SSH | 22 | My IP |

Leave outbound rules as they are. The model's rule names the app's security
group rather than an IP address (security group chaining, Lecture 14), so only
instances in `pantry-app-sg` can reach port 8000.

## Part 2. The model instance (vLLM)

### 2.1 Launch it

**EC2 → Instances → Launch instances**:

- Name: `pantry-model`
- AMI: **Ubuntu Server 24.04 LTS**, 64-bit (x86)
- Instance type: **m7i-flex.large** (Lecture 12's recommendation; check the
  wizard shows "Free tier eligible" for your account)
- Key pair: `pantry-key`
- Network settings → **Select existing security group** → `pantry-model-sg`
- Storage: **30 GiB** gp3 (the vLLM image is large)

Click **Launch instance**. Open the instance and copy two values from its
**Details** tab:

- **Public IPv4 address**: used only for SSH, as `<MODEL_PUBLIC_IP>`
- **Private IPv4 address** (like `172.31.x.x`): what the app uses, as `<MODEL_PRIVATE_IP>`

### 2.2 Install Docker (on the model instance)

```bash
ssh -i ~/Downloads/pantry-key.pem ubuntu@<MODEL_PUBLIC_IP>
```

Type `yes` the first time. Then, on the instance (from Lecture 12):

```bash
sudo apt update
sudo apt install -y docker.io git
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
newgrp docker
```

### 2.3 Start vLLM

Still on the model instance:

```bash
git clone https://github.com/<GITHUB_USER>/pantry-referral.git
export VLLM_API_KEY="$(openssl rand -hex 24)"
echo "$VLLM_API_KEY"
```

**Copy the printed key into a note.** The app needs the same value in Part 3.
If the repo is private, `git clone` asks for a username and password: use your
GitHub username and a
[personal access token](https://github.com/settings/tokens?type=beta) with
read access to this repository, not your GitHub password.

```bash
./pantry-referral/deploy/model/run-vllm.sh
docker logs -f vllm
```

The first start downloads the image and the model, which can take 5–15
minutes. Wait until the log shows `Application startup complete`, then press
**Ctrl+C** to stop following the log. vLLM keeps running in the background.

### 2.4 Check vLLM answers (on the model instance)

```bash
curl -s http://localhost:8000/v1/models -H "Authorization: Bearer $VLLM_API_KEY"
```

You should see JSON containing `Qwen/Qwen2.5-0.5B-Instruct`. Without
the key, vLLM refuses the request:

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8000/v1/models   # 401
```

Type `exit` to leave the instance.

## Part 3. The app instance (nginx + app + PostgreSQL)

### 3.1 Launch it

**Launch instances** again:

- Name: `pantry-app`
- AMI: **Ubuntu Server 24.04 LTS**, 64-bit (x86)
- Instance type: **t3.small** if the wizard marks it Free tier eligible,
  otherwise **t3.micro**
- Key pair: `pantry-key`
- Security group: **select existing** → `pantry-app-sg`
- Storage: **20 GiB** gp3

Copy its **Public IPv4 address** as `<APP_PUBLIC_IP>`.

### 3.2 Install Docker and Compose (on the app instance)

```bash
ssh -i ~/Downloads/pantry-key.pem ubuntu@<APP_PUBLIC_IP>
```

```bash
sudo apt update
sudo apt install -y docker.io docker-compose-v2 git
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
newgrp docker
```

### 3.3 Get the code and write the settings

```bash
git clone https://github.com/<GITHUB_USER>/pantry-referral.git
cd pantry-referral
cp .env.example .env
openssl rand -hex 24          # copy this: it becomes the database password
nano .env
```

In the editor, set these lines and leave the rest as they are:

```
POSTGRES_PASSWORD=<the value openssl just printed>
VLLM_BASE_URL=http://<MODEL_PRIVATE_IP>:8000/v1
VLLM_API_KEY=<the key from Part 2.3>
```

Save with **Ctrl+O**, **Enter**, then exit with **Ctrl+X**.

### 3.4 Check the app host can reach vLLM privately

```bash
curl -s http://<MODEL_PRIVATE_IP>:8000/v1/models -H "Authorization: Bearer <VLLM_API_KEY>"
```

You should see the same JSON as in Part 2.4. If the command hangs, recheck the
`pantry-model-sg` rule for port 8000 (Part 1).

### 3.5 Start the stack

```bash
docker compose up -d --build
docker compose ps
```

The first build takes a few minutes. `docker compose ps` should list `nginx`,
`app` and `db` as running, and only nginx shows a published port
(`0.0.0.0:80->80/tcp`).

### 3.6 Create the admin account (one time)

```bash
docker compose exec app create-admin
```

It asks for a username and a password, twice. Nothing appears while you type
the password; that is normal. Running it again reports that an admin already
exists and changes nothing.

### 3.7 Load the pantry directory

```bash
docker compose exec app import-pantries
```

It ends with a line like `Loaded … pantries with … distribution slots`. Run it
again whenever you want fresh data.

### 3.8 Open the app

Browse to `http://<APP_PUBLIC_IP>`. The browser will say "Not secure" because
the prototype uses HTTP, not HTTPS. Sign in with the admin account.

---

## Part 4. Deployment checks

Run these in order and record each result in the README's results table. Use
two browser sessions: a normal window for the admin and a private or incognito
window for the regular user, so they have separate cookies.

1. **Admin creates a regular account.** In the admin window: **Manage
   accounts** → create `volunteer1` with a password.
2. **The regular user signs in separately.** In the private window, sign in
   as `volunteer1`.
3. **Generate and save a result.** Search ZIP `20747`, Saturday, 09:00–12:00,
   then **Write a referral sheet**. Wait for the draft, which can take up to a
   minute. Review the note, fix anything the check flagged, and click **Save
   sheet**. Copy the saved sheet's address (`/sheets/<N>`).
4. **Log out, and new input needs a login.** Click **Log out**. Opening
   `http://<APP_PUBLIC_IP>/search?area=20747&day=5&start=09:00&end=12:00`
   sends you to the sign-in page. From your laptop, a direct request is refused:
   ```bash
   curl -i -X POST http://<APP_PUBLIC_IP>/sheets -d "area=20747&day=5&start=09:00&end=12:00"
   ```
   Expect `HTTP/1.1 401 Unauthorized` and `{"detail":"Sign in required"}`.
5. **Restart the application.** On the app instance:
   ```bash
   docker compose restart app
   ```
   (`docker compose down` then `up -d` also works. **Never** add `-v`, which
   deletes the database volume.)
6. **Retrieve the saved result.** Sign in again as `volunteer1`, open
   **My sheets**, and open the sheet from step 3.
7. **The regular user cannot create accounts.** Still as `volunteer1`, open
   `http://<APP_PUBLIC_IP>/admin/users`: the server answers
   `{"detail":"Admins only"}` (HTTP 403). To show a creation attempt directly,
   copy the `session_token` cookie from the browser (DevTools → Application or
   Storage → Cookies) and run:
   ```bash
   curl -i -X POST http://<APP_PUBLIC_IP>/admin/users \
     -H "Cookie: session_token=<VOLUNTEER_SESSION_TOKEN>" \
     -d "username=mallory&password=mallory-password"
   ```
   Expect `403 Forbidden`. In the admin window, **Manage accounts** still shows
   no `mallory`.
8. **The admin deletes the regular user.** In the admin window, delete
   `volunteer1`.
9. **The deleted user's session and login fail.** In the private window,
   refresh the sheet page: you are sent to the sign-in page. Signing in as
   `volunteer1` with the old password shows "Invalid username or password."

## Part 5. Trace one request and record a measurement

1. Generate one more sheet (steps 1–3 with a new user, or before step 8).
2. On the **app instance**, the app logs each model call:
   ```bash
   docker compose logs app | grep -E "vLLM reply|sheet for user"
   ```
   e.g. `app.llm: vLLM reply in 8421 ms, 97 completion tokens`.
3. On the **model instance**, vLLM logs the same request arriving:
   ```bash
   docker logs vllm 2>&1 | grep "chat/completions" | tail -3
   ```
   e.g. `"POST /v1/chat/completions HTTP/1.1" 200 OK`, with the
   app instance's private IP as the client address. Together these show the
   request going from the app to vLLM over the private network.
4. After writing a few sheets (five or more gives steadier numbers), summarize
   them on the app instance:
   ```bash
   docker compose exec app latency-report
   ```
   Copy the output into the README. Latency here means the time from the app
   sending the chat request to receiving the full reply, measured inside the
   app; it does not include the database search or page rendering.

## Part 5b. Load test: what happens with many requests at once

Run this when nobody is using the app; it keeps the model busy for a few
minutes. On the **app instance**:

```bash
docker compose exec app load-test
```

It sends 1, then 5, 10 and 20 simultaneous copies of a real referral prompt
straight to vLLM and prints a table to paste into the README: latency per
request (median, p90, slowest), the server's total tokens per second, and
sheets per minute. While it runs, you can watch the model instance work with
`docker stats vllm` (CPU near 200% means both vCPUs are busy).

Options: `--levels 1,2,4,8` to choose the levels, `--rounds 2` to repeat each
level, `--csv /tmp/load.csv` to also save a CSV (copy it out with
`docker compose cp app:/tmp/load.csv .`).

**The app's request limit.** The app lets at most `VLLM_MAX_CONCURRENT` (20)
notes be written at once; others wait up to `VLLM_QUEUE_WAIT_SECONDS` (60) for
a slot, then get "The model is busy" instead of a two-minute timeout. To see
it work, send more requests than the limit through it:

```bash
docker compose exec app load-test --levels 30 --limit 20 --wait 60
```

The "Turned away (busy)" column counts the requests the limit refused. To see
it in the browser, set `VLLM_MAX_CONCURRENT=1` and `VLLM_QUEUE_WAIT_SECONDS=5`
in `.env`, run `docker compose up -d`, and click **Write a referral sheet** in
two browser windows at once: the second gets the busy message. Set both back
and run `docker compose up -d` again afterwards.

## Part 5c. Compare two models

vLLM serves one model at a time, so this runs the same 10 searches through
each model in turn and compares the runs. The README's comparison was made
this way. Allow about 30 minutes, and keep the app idle: while vLLM serves a
model other than the app's `VLLM_MODEL`, the app cannot write notes.

1. **App instance**, with the default model (Qwen) running:
   ```bash
   docker compose exec app evaluate-model --out /tmp/qwen.json
   docker compose cp app:/tmp/qwen.json ~/qwen.json      # keep a copy on the host
   ```
2. **Model instance**: start the other model with the **same** key:
   ```bash
   cd ~/pantry-referral && git pull
   export VLLM_API_KEY="<VLLM_API_KEY>"
   VLLM_MODEL=HuggingFaceTB/SmolLM2-135M-Instruct ./deploy/model/run-vllm.sh
   docker logs -f vllm          # wait for "Application startup complete", then Ctrl+C
   ```
3. **App instance**: run the same searches through it and compare:
   ```bash
   docker compose exec app evaluate-model --model HuggingFaceTB/SmolLM2-135M-Instruct --out /tmp/smollm.json
   docker compose cp app:/tmp/smollm.json ~/smollm.json
   docker compose exec app compare-models /tmp/smollm.json /tmp/qwen.json \
     --labels "SmolLM2,Qwen" --recheck --examples 2
   ```
   `--recheck` judges every run with the current output check. Don't run
   `import-pantries` between runs: it can change which searches are picked.
4. **Model instance**: switch back with `./deploy/model/run-vllm.sh` (no
   `VLLM_MODEL`), then write a test note in the app.

## Part 6. Show the database and model are private

From your **laptop**:

```bash
curl -m 5 http://<MODEL_PUBLIC_IP>:8000/v1/models    # times out: port 8000 is closed to the internet
curl -m 5 http://<APP_PUBLIC_IP>:5432                 # fails: PostgreSQL is not published
curl -m 5 http://<APP_PUBLIC_IP>:8000                 # fails: the app is reachable only through nginx
```

On the app instance, `docker compose ps` shows no published ports for `app` or
`db`.

## Part 7. Shut down to stop charges

- **Between sessions:** **EC2 → Instances**, select both, **Instance state →
  Stop**. Stopped instances are not charged for compute, but their disks
  (EBS) still are. When you start them again, the **public** IPs change (use
  the new one in your browser) but the **private** IP of `pantry-model` stays
  the same, so `.env` does not change. vLLM and the app stack start on their
  own.
- **After grading:** select both instances, **Instance state → Terminate**.
  Then delete the two security groups and the `pantry-key` key pair. Check
  **EC2 → Elastic IPs** and **EC2 → Volumes** are empty, and look at **Billing
  → Bills** a day later to confirm nothing is still running.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| "The model server is not responding" on the sheet page | Wrong `VLLM_BASE_URL` or key, vLLM still starting, or the port 8000 rule | Repeat Part 3.4; check `docker logs vllm`; after editing `.env`, run `docker compose up -d` |
| `docker compose up` says `Set POSTGRES_PASSWORD in .env` | `.env` missing or the line is empty | Repeat Part 3.3 |
| Browser can't reach `http://<APP_PUBLIC_IP>` | Port 80 rule missing, or the instance was restarted and has a new public IP | Check `pantry-app-sg`; copy the current public IP |
| `permission denied` running `docker` | The group change hasn't applied | Run `newgrp docker`, or log out and SSH in again |
| 504 Gateway Timeout while writing a sheet | The model took over 180 s | Lower `VLLM_MAX_TOKENS` in `.env`, then `docker compose up -d` |
