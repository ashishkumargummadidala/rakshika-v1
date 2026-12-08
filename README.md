# Rakshika (working title)

A personal-safety web app that installs on a phone like an app (PWA).

**What works in v1**
- **SOS**: 5-second cancellable countdown, then your real GPS location goes to your trusted contacts. Shows exactly how many messages were delivered. If the server can't text them, it offers your phone's own SMS app with the message pre-filled, which also works offline.
- **Safety timer**: runs on the server, so it fires even if your phone is locked or dead. Needs automatic SMS configured (Twilio) to actually text anyone; otherwise it only logs the alert, and the app says so.
- **Trusted contacts** (max 5, each needs a "they agreed" confirmation), **Log** of reports and alerts, **Fake call**, **Loud-noise trigger** (volume only, not AI).
- Account: download all your data, delete your account (removes everything).

**What it is not**: it does not contact police, it is not an emergency service, and the old "voice AI" is gone because it was trained on random numbers. A real model needs real audio data.

## Run it
```
pip install -r requirements.txt
python app.py          # http://localhost:5000
python -m pytest tests # 18 tests
```

## Use it on a phone
GPS, microphone, install-to-home-screen and the service worker all require **HTTPS**. `http://192.168.x.x` on your Wi-Fi will NOT work for those. Options:
1. Quick demo: run an HTTPS tunnel to port 5000 (e.g. `cloudflared tunnel --url http://localhost:5000` or ngrok) and open the URL on your phone.
2. Real use: deploy behind HTTPS and set `COOKIE_SECURE=1` and `TRUST_PROXY=1`. Run with `gunicorn -w 1 --threads 4 wsgi:app` (one worker: rate limits are in-process memory). SQLite is stored in `instance/`; put that on a persistent disk.

Then in Chrome (Android): menu > Install app. Safari (iOS): Share > Add to Home Screen.

**Background limits**: a web app cannot track you or listen in the background on a phone. The loud-noise trigger and live location only work while the screen is open. The server-side safety timer is the part that works with the phone locked.

## Automatic SMS
Set `TWILIO_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM` (see `.env.example`). Twilio trial accounts can only text verified numbers, and sending to Indian numbers may need sender registration; check Twilio's current rules before relying on it.

## Before you publish
Fill `OPERATOR_NAME`, `SUPPORT_EMAIL`, `OPERATOR_ADDRESS`. `/privacy` and `/terms` are drafts that match this code; have a lawyer review them for your jurisdiction. Not done: password reset (no email stored, by design), 2FA, independent security audit, accessibility testing with a real screen reader.

