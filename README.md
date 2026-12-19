# social-images

Public helper repo for the AI Made Simple Instagram account (levelup-for-all).

- **Post to Instagram** (`.github/workflows/post.yml`, every 15 minutes): posts the items in `queue/` when their time
  comes, then moves each to `posted/` with its link. Media waits as assets of the release `queue` and is deleted once
  posted. A post more than 3 hours late is held, not posted. A failed run emails the repo owner.
- `tmp/`: pictures sit here for a minute while Instagram copies them.
- Secrets: `IG_TOKEN`, `IG_ID` (repo settings). Nothing here is filled in by hand: the queue is written by
  `tools/social.py` in the private video-series repo, and this README, the poster and the workflow are copied from its
  `pipeline/cloud/` folder (`social.py cloud-deploy`).
