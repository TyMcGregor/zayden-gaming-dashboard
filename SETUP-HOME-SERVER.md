# Moving Zayden's dashboard to the home server

When you're done, the dashboard runs on `ty-ai-server` and refreshes itself every
evening at 7 PM. Zayden opens it at **http://192.168.1.103:8044** on the home Wi-Fi.
It shows real watch hours and the monetization checklist.

About 45 minutes total. Do the parts in order.

> **Do this first, today (2 minutes):** open YouTube Studio for Zayden's channel →
> **Earn**. It shows the official watch-hour count. If it says he's eligible, apply
> now. After **February 1, 2027**, new channels need 8,000 hours instead of 4,000.

---

## Part 1 — Gather the three settings (10 min)

GitHub won't show its stored secrets again, so you collect them fresh.

1. **YouTube API key.** Go to console.cloud.google.com and pick the
   **Zayden Dashboard** project at the top. Then open **APIs & Services → Credentials**
   and click **Show key** next to the existing API key. Copy it.
2. **Channel ID.** On youtube.com/@ZaydenGaming44, click the description, scroll down,
   then **Share channel → Copy channel ID**. It starts with `UC`.
3. **Claude key.** Go to console.anthropic.com → **API Keys → Create Key** and name it
   `zayden-dashboard-server`. Copy it now, because it's shown only once.

Keep all three in a note for Part 3. Delete the note afterward.

## Part 2 — Turn on the real YouTube numbers (15 min, on your Windows PC)

This is the one-time sign-in that unlocks real watch hours and the Mission Intel
section. It gives **read-only** access, so it can't post, delete or change anything.

**A. Google Cloud setup** (same Zayden Dashboard project as above):

1. **APIs & Services → Library** → search **YouTube Analytics API** → **Enable**.
2. Left menu → **Google Auth Platform** (or **OAuth consent screen** on older screens).
   - **Branding:** app name `Zayden Dashboard`, your email for both email fields → Save.
   - **Audience:** User type **External**. Then click **Publish app** → Confirm.
     *This step matters.* If you leave the app in "Testing," Google cancels the
     sign-in every 7 days and the real numbers stop.
   - **Clients → Create client** → Application type **Desktop app** → name
     `dashboard` → Create → **Download JSON**.
3. Rename the downloaded file to `client_secret.json` and move it into
   `C:\Ai Projects\zayden-gaming-dashboard\secrets\` (create the `secrets` folder).

**B. Sign in.** Open PowerShell and run these two commands:

```powershell
cd "C:\Ai Projects\zayden-gaming-dashboard"
```

```powershell
.\.venv\Scripts\python scripts\authorize.py
```

A browser opens. Sign in with **the Google account that owns Zayden's channel**. If it
asks you to pick a channel, pick Zayden Gaming. You'll see "Google hasn't verified this
app." That's expected, since you made the app yourself: click **Advanced → Go to
Zayden Dashboard**, then **Continue**.

PowerShell should then print `Signed in as channel: Zayden Gaming`. If it shows a
different channel, run the command again and pick the right account.

## Part 3 — Install on the server (15 min)

From PowerShell on your PC:

```powershell
ssh tygregg@100.104.100.125
```

Now you're on the server. Run these one at a time:

```bash
git clone https://github.com/tymcgregor/zayden-gaming-dashboard.git ~/zayden-gaming-dashboard
```

```bash
cd ~/zayden-gaming-dashboard && mkdir -p secrets && cp .env.example .env && nano .env
```

Paste your three values after the `=` signs. Save with **Ctrl+O, Enter**, then exit with **Ctrl+X**.

Open a **second** PowerShell window on your PC (leave the server one open) and copy
the sign-in file over:

```powershell
scp "C:\Ai Projects\zayden-gaming-dashboard\secrets\analytics_token.json" tygregg@100.104.100.125:~/zayden-gaming-dashboard/secrets/
```

Back in the server window:

```bash
bash deploy/install.sh
```

It takes about a minute. It should end with `Dashboard is up: http://192.168.1.103:8044/`
and the time of the next refresh. If it complains about `python3-venv`, run
`sudo apt install -y python3-venv` and run the install line again.

## Part 4 — Give Zayden the link

On his computer, bookmark **http://192.168.1.103:8044**. It works on the home Wi-Fi, and
on any of your devices that are on Tailscale (`http://100.104.100.125:8044`).

If it doesn't load on his computer but works on yours over Tailscale, the server's
firewall is blocking it. On the server, run `sudo ufw allow from 192.168.1.0/24 to any port 8044`.

Reminder from the server project: the server's home address (`192.168.1.103`) isn't
reserved in UniFi yet. If the router hands out a different address, this bookmark
breaks. Reserving it is Phase 1, Step 12.

## Part 5 — Tick off Dad's jobs

The checklist has jobs only you can confirm: 2-Step Verification, no strikes,
advanced features, AdSense, applied. As you finish each one, mark it on the server:

```bash
nano ~/zayden-gaming-dashboard/parent_checklist.json
```

Change `false` to `true`, then save and exit. It shows up at the next evening refresh. To refresh right away:

```bash
systemctl --user start zayden-dashboard-update
```

Once he's accepted into the Partner Program, set `"in_ypp": true`. The page then
switches to the "Monetized" banner, plus a reminder to accept the new 2027 terms by Jan 31.

## Part 6 — Retire the GitHub version

The GitHub schedule is already off in this update. Once the server version works:
on github.com, open the repo → **Settings → Pages** → **Unpublish site**. Then go to
**Settings → Secrets and variables → Actions** and delete the three secrets. They're
not needed there anymore.

---

## When something's off

| What you see | What to do |
|---|---|
| Page says "Mission Intel is locked" | The sign-in didn't work. On the server: `journalctl --user -u zayden-dashboard-update -n 40`. If it says "re-run authorize.py", redo Part 2B and the `scp` line. |
| Page stopped updating | `systemctl --user list-timers` shows the next run. `journalctl --user -u zayden-dashboard-update -n 40` shows the last one. |
| Quests look generic every day | The Claude key in `.env` is wrong or out of credit. The log says "Claude coaching failed". |
| Getting a newer version of the code later | `cd ~/zayden-gaming-dashboard && git pull && bash deploy/install.sh` |

**Cost:** YouTube is free. The Claude call runs once a day and costs a few cents,
roughly $1–2 a month.
