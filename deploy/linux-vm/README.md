# Running this bot on a cloud VM (GCP e2-micro, fallback Vultr)

Why: the current Mac setup (`ibc/`, `scripts/com.bengyu.ibkr-cycle.plist`) needs the
laptop awake and IB Gateway logged in through US market hours, which fall overnight
Singapore time. A small always-on VM removes that dependency. See
`docs/HANDOFF.md` / chat history for how that tradeoff was decided.

This folder is the Linux port of `ibc/` (which stays in place for the Mac). Same IBC
engine, same config keys, same bot code -- only the OS-level glue (launchd -> systemd,
restart times recomputed for UTC, Xvfb added since there's no desktop session) changes.

## What's scripted here vs. what's yours to do

I can't create cloud accounts, enter payment details, or accept a provider's terms --
that part is yours. Everything after "you have a VM you can SSH into" is scripted.

| Step | Who |
|---|---|
| Create GCP (or Vultr) account, add billing | **You** |
| Create the VM instance | **You** (exact command below) |
| SSH in, copy project code over | **You** (command below) |
| Install Java/Xvfb/IB Gateway/IBC, systemd unit, cron | `setup-vm.sh` (scripted) |
| Fill in IBKR login in `config.ini` | **You**, on the VM directly -- never paste your
  IBKR password into this chat |
| Start the Gateway service, verify | **You**, one command each (listed at the end of
  `setup-vm.sh`'s output) |

## 1. Create the VM

### Option A: GCP e2-micro (try first -- free forever in the right region)

1. Create a account at https://cloud.google.com/free if you don't have one (needs a
   card on file for identity verification even on the free tier -- GCP won't charge it
   as long as you stay on the free-tier instance type/region).
2. Create a project, enable the Compute Engine API (the console prompts you the first
   time you visit Compute Engine).
3. Install the `gcloud` CLI locally (https://cloud.google.com/sdk/docs/install) and run
   `gcloud init` to log in and pick the project -- this is interactive (your Google
   login), so run it yourself in a terminal.
4. Create the instance (must be in `us-west1`, `us-central1`, or `us-east1` for the free
   e2-micro -- the actual `ibkr-bot` instance ended up in `us-central1-f`, which is what
   every command in this file now uses):

```bash
gcloud compute instances create ibkr-bot \
  --zone=us-central1-f \
  --machine-type=e2-micro \
  --image-family=ubuntu-2204-lts \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-standard
```

Once `gcloud` is authenticated on your Mac, tell me and I can run this `gcloud compute
instances create` command for you (and the `rsync`/`ssh` steps below) rather than you
typing them -- but the account creation and `gcloud init` login itself has to be you.

5. **Do not open port 4002 to the internet.** The default GCP firewall only allows SSH
   (22) in, which is correct -- leave it that way. The bot's Gateway connection is
   `127.0.0.1:4002` on the VM itself, nothing external needs that port.

### Option B: Vultr (fallback if GCP e2-micro capacity/free-tier doesn't work out)

1. Create an account at https://www.vultr.com, add a payment method (no free tier here
   -- expect ~$3.50-6/month for 512MB-1GB).
2. Deploy a "Cloud Compute" instance: Ubuntu 22.04, smallest plan, add your SSH key
   during creation (Vultr's console walks through this -- paste your Mac's
   `~/.ssh/id_ed25519.pub` or generate one with `ssh-keygen` first).
3. Same firewall note as above: only allow SSH in, leave the Gateway's API port closed
   to the internet.

## 2. Copy the project to the VM

From your Mac, once `gcloud` is authenticated (`gcloud init`, see above). `gcloud compute
scp` has no `--exclude` flag, so use `tar` piped over SSH instead (also faster -- skips
sending `.venv` and `backtest/` over the network at all, rather than copying then
deleting):

```bash
cd /Users/bengyu/Claude-IBKR && tar \
  --exclude='.venv' --exclude='__pycache__' --exclude='logs' --exclude='state' \
  --exclude='.git' --exclude='backtest' --exclude='.DS_Store' \
  -czf - . | gcloud compute ssh ibkr-bot --zone=us-central1-f \
  --command="mkdir -p ~/ibkr-bot && tar -xzf - -C ~/ibkr-bot"
```

Excluded and why: `.venv` (the VM builds its own), `__pycache__`/`.DS_Store` (junk),
`logs`/`state` (the VM keeps its own watchlist/positions, separate from your Mac's),
`backtest` (246MB of research/backtest data and scripts the live bot never imports --
confirmed by grepping `cycle.py`/`bot.py`/`src/` for any import of it).

## 3. Provision the VM

SSH in, then:

```bash
gcloud compute ssh ibkr-bot --zone=us-central1-f
cd ~/ibkr-bot/deploy/linux-vm
chmod +x setup-vm.sh
./setup-vm.sh
```

Run it in this **foreground, interactive SSH session, and stay connected** -- it takes
several minutes on an e2-micro's shared vCPU (mostly the IB Gateway installer and the
pandas/numpy pip install). Backgrounding it (`... & disown`) over a one-shot
`--command=` SSH invocation does NOT survive that SSH session closing on a stock
Ubuntu image (no `loginctl enable-linger`) -- we hit this ourselves and the install got
silently killed partway through. If you want it detached, run it inside `tmux`/`screen`
instead.

It installs Java/Xvfb/IB Gateway/IBC, a 2GB swapfile (an e2-micro's 1GB RAM is tight
once Gateway+Xvfb+the bot are all running), the `ibkr-gateway` systemd service, and the
cron job for `cycle.py`. It auto-detects whatever Gateway version the stable-channel
installer actually gives you and symlinks it into the path IBC's `ibcstart.sh` expects
on Linux (`~/Jts/ibgateway/<version>`, confirmed by reading that script -- the installer
itself puts the binaries flatly at `~/ibgateway`, not there). It stops short of starting
the Gateway service, because you still need to fill in `~/ibc/config.ini` with your IBKR
login first -- the script's final output lists the exact remaining commands (edit
config, `systemctl start`, watch the log, run `test_connect.py`).

## 4. Decide what happens to the Mac setup

Once the VM is confirmed working (a real trading-day cycle fires correctly from there),
stop the Mac's versions so the two don't both place orders against the same paper
account:

```bash
launchctl bootout gui/$(id -u)/com.bengyu.ibkr-cycle
bash /Users/bengyu/Claude-IBKR/ibc/uninstall.sh
```

Don't do this until the VM path is verified -- keep the Mac as the known-working
fallback until then.
