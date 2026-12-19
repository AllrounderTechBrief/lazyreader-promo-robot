# Lazy Reader promo robot

Runs without Claude, without a subscription, without fees. PC uploader -> private GitHub Releases -> text maker (GitHub Actions) -> Buffer.

**Safe by default:** `config/settings.json` has `"dry_run": true`. The publisher only prints its plan until you change that.

## JP: what you do, in order (about 15 minutes)
1. **Create the repo.** github.com > New repository > name `lazyreader-promo-robot` > **Private** > tick "Add a README" > Create.
2. **Put these files in it.** Unzip the zip. Double-click `push-to-github.bat` (needs Git; a browser window asks you to sign in to GitHub once). No passwords in chat or in files.
3. **Build the PC uploader.** GitHub repo > Actions > "Build uploader EXE" > Run workflow. After 3 minutes: repo > Releases > `tools` > download `LazyReaderPromoUploader.exe`.
4. **GitHub token for the uploader.** GitHub > Settings > Developer settings > Fine-grained tokens > Generate. Repository access: only `lazyreader-promo-robot`. Permissions: Contents = Read and write. Open the EXE > "Set GitHub token" > paste. (Stored encrypted for your Windows user.)
5. In the EXE press **Dry run** (shows what would upload), then **Install schedule** (logon, unlock, wake, every 6 h), then **Sync now**.
6. **Buffer keys (two accounts).** In each Buffer account: Settings > API > create key. GitHub repo > Settings > Secrets and variables > Actions > New secret. Key of the dublindiaries6 account (YouTube, Instagram, Facebook): `BUFFER_API_KEY_2`. Key of the old account: `BUFFER_API_KEY`. An account without a key is skipped. Which channels each account posts to: `accounts` in `config/settings.json`.
7. Actions > "Publisher" > Run workflow with `dry` = true. Read the plan in the log.
8. When you say yes: change `"dry_run"` to `false` in `config/settings.json`. The publisher then runs every Sunday 18:00 Dublin time.

## What happens by itself
- **New video in the folder** -> uploader (SHA-256, waits until the file stops changing, one at a time) -> release `lib-001` ... (900 files each) -> text maker wakes up.
- **Text maker** (once per new file): ffprobe, 6 frames (the last one catches end cards), speech (faster-whisper small), on-screen text (tesseract), local vision model (Qwen2.5-VL 3B, fallback Moondream). Texts go to `metadata/<sha>/metadata.json`. The model only writes a hook and a title; footer, links and hashtags come from `config/lazyreader-brand.yml`. If the model fails or says something not allowed, a template from that file is used. Hindi and Gujarati always use templates.
- **Held** (an issue "HELD: ..." opens, nothing is posted): WhatsApp/chat, best/No.1, ratings, prices, competitor names, "Google Play / coming soon", landscape, over 180 s, analysis failed, no "Lazy Reader" name anywhere, Hindi/Gujarati video that mentions PDF.
- **First 5 new videos** (and every re-check file) open an issue "Approve: ..." with the texts. Reply `ok` (or `ok ai` if people in it are AI) or `no`. Only the repo owner counts. After the 5th, videos without a warning are approved automatically.
- **Publisher** (Sunday 18:00 Dublin): fills the next 2 weeks per channel. YouTube Tue/Thu/Sat, Instagram and Facebook Wed/Fri/Sun, all 14:30 Dublin (change in `settings.json`). New approved videos first, then random without repeats until all have been used. Old public items go to Buffer by URL, private ones by bytes. The asset id is saved before the post is made; after a timeout the robot checks Buffer's queue first, so nothing is posted twice.
- **Stop everything:** `"paused": true` in `config/settings.json`.

## Limits
- GitHub Free private: about 2,000 Linux minutes a month. The text maker is capped at 1,200 min/month (`textmaker.minutes_cap_per_month`) and 4 videos per run. Without a payment method GitHub stops, it does not bill. The Windows build costs about 6 minutes once.
- Buffer free: 3 channels, 10 queued posts per channel (2 weeks of slots fits).
- Two free Buffer accounts, each with its own 3 channels and 10-post queue per channel. Check Buffer's terms allow two accounts. Metricool is not used (its API needs a paid plan).
- The robot cannot judge family photos or unlabelled AI people. Put only publishable videos in the folder.
- Videos over 90 MB use Buffer's chunked tus path: written from Buffer's description, **not tested live yet**.
- Images in the folder are not uploaded in version 1 (videos only).

## Files
`promo/` code · `config/` settings and brand texts · `data/` library, old decisions, skip list · `state/` posting memory · `metadata/` texts per video · `tests/` (`python -m pytest tests`)
