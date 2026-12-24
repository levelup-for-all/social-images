#!/usr/bin/env python3
"""The cloud half of Instagram posting: runs in GitHub Actions in levelup-for-all/social-images, every 5 minutes,
so posts go out on time with the PC off (creator, 2026-12-19).

The PC (tools/social.py post-due, or cloud-queue) puts each approved post in that repo ahead of time:
    queue/<id>.json      {id, at, kind: reel|image|carousel, caption, alt, media: [asset names], thumb_offset}
    release "queue"      the media files (assets named <id>__<file>)
This script posts what is due, in order, then moves the item to posted/<id>.json (with the permalink) and deletes its
media. A post more than LATE_HOURS late is held, never posted in a burst: give it a new time in social_plan.yaml.
A failed post is tried again next run; the run then ends in failure so GitHub emails the owner.
Instagram can answer "Application request limit reached" and publish the post anyway (2026-12-24: 33 copies of one
post), so an error never counts as "not posted": before every post, and after a publish error, the account's own recent
posts are checked for this caption. If that check fails, nothing is posted.

Needs: IG_TOKEN and IG_ID (repo secrets), GH_TOKEN (the workflow token), GITHUB_REPOSITORY. Standard library only.
Kept in video-series/pipeline/cloud/ and copied to the image repo by `social.py cloud-deploy`.
"""
import base64
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPH = "https://graph.facebook.com/v23.0"
LATE_HOURS = 3
ROOT = pathlib.Path(__file__).resolve().parent.parent          # the image repo checkout
REPO = os.environ.get("GITHUB_REPOSITORY", "levelup-for-all/social-images")
TOKEN, IG = os.environ.get("IG_TOKEN", ""), os.environ.get("IG_ID", "")


class Fail(Exception):
    pass


def call(method, url, params=None, data=None, headers=None, timeout=120):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")
        try:
            msg = json.loads(msg).get("error", {}).get("message", msg)
        except ValueError:
            pass
        raise Fail(f"{e.code} from {url.split('?')[0].replace(TOKEN, '***')}: {str(msg)[:300]}") from None


def ig(method, path, **params):
    params["access_token"] = TOKEN
    if method == "GET":
        return call("GET", f"{GRAPH}/{path}", params)
    return call("POST", f"{GRAPH}/{path}", data=urllib.parse.urlencode(params).encode())


def gh(*args, stdin=None):
    r = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True)
    if r.returncode:
        raise Fail(f"GitHub: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def wait_ready(cid, label):
    for _ in range(120):
        st = ig("GET", cid, fields="status_code,status")
        if st.get("status_code") == "FINISHED":
            return
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise Fail(f"{label}: Instagram could not process it: {st.get('status')}")
        time.sleep(5)
    raise Fail(f"{label}: still processing after 10 minutes")


def download(asset, tmp):
    gh("release", "download", "queue", "-R", REPO, "-p", asset, "-D", str(tmp), "--clobber")
    return tmp / asset


def public_urls(item, files):
    """Images: put them in the repo just while Instagram copies them (raw URLs), as the PC tool did."""
    urls, put = [], []
    for f in files:
        path = f"tmp/{item['id']}/{f.name.split('__', 1)[-1]}"
        body = json.dumps({"message": f"add {path} (for an Instagram post)", "content": base64.b64encode(f.read_bytes()).decode()})
        r = json.loads(gh("api", "-X", "PUT", f"repos/{REPO}/contents/{path}", "--input", "-", stdin=body))
        put.append((path, r["content"]["sha"]))
        urls.append(f"https://raw.githubusercontent.com/{REPO}/main/{path}")
    for u in urls:
        for _ in range(30):
            try:
                with urllib.request.urlopen(urllib.request.Request(u, method="HEAD"), timeout=20) as r:
                    if r.status == 200:
                        break
            except urllib.error.URLError:
                pass
            time.sleep(2)
    return urls, put


def drop(put):
    for path, sha in put:
        try:
            gh("api", "-X", "DELETE", f"repos/{REPO}/contents/{path}", "-f", f"message=remove {path} (posted)", "-f", f"sha={sha}")
        except Fail as e:
            print(f"  note: could not remove {path}: {e}")


def already_live(item):
    """The first post on the account with this caption since the item was due, or None. Raises Fail if it can't tell."""
    since = dt.datetime.fromisoformat(item["at"]) - dt.timedelta(minutes=5)
    want = " ".join(item["caption"].split())
    live = ig("GET", f"{IG}/media", fields="id,permalink,timestamp,media_type,caption", limit="50")["data"]
    same = [m for m in live if " ".join(m.get("caption", "").split()) == want
            and dt.datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z") >= since]
    if not same:
        return None
    first = min(same, key=lambda m: m["timestamp"])
    return {k: first[k] for k in ("id", "permalink", "timestamp", "media_type")}


def post_item(item, tmp):
    live = already_live(item)
    if live:
        print("  already on Instagram (an earlier run published it): not posting again", flush=True)
        return live
    files = [download(a, tmp) for a in item["media"]]
    kind, cap = item["kind"], item["caption"]
    if kind == "reel":
        c = ig("POST", f"{IG}/media", media_type="REELS", upload_type="resumable", caption=cap, share_to_feed="true",
               thumb_offset=str(item.get("thumb_offset", 2500)))
        data = files[0].read_bytes()
        call("POST", c["uri"], data=data, timeout=600,
             headers={"Authorization": f"OAuth {TOKEN}", "offset": "0", "file_size": str(len(data))})
        wait_ready(c["id"], "reel")
        cid = c["id"]
    else:
        urls, put = public_urls(item, files)
        try:
            if kind == "image":
                cid = ig("POST", f"{IG}/media", image_url=urls[0], caption=cap, alt_text=item.get("alt", ""))["id"]
            else:
                kids = [ig("POST", f"{IG}/media", image_url=u, is_carousel_item="true")["id"] for u in urls]
                for k in kids:
                    wait_ready(k, "slide")
                cid = ig("POST", f"{IG}/media", media_type="CAROUSEL", children=",".join(kids), caption=cap)["id"]
            wait_ready(cid, kind)
        finally:
            drop(put)
    try:
        m = ig("POST", f"{IG}/media_publish", creation_id=cid)
        return ig("GET", m["id"], fields="id,permalink,timestamp,media_type")
    except (Fail, OSError) as e:
        print(f"  publish answered with an error: {e}; checking whether it went out", flush=True)
        for _ in range(4):
            time.sleep(15)
            live = already_live(item)
            if live:
                return live
        raise Fail(f"not on Instagram after the error: {e}") from None


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def commit(msg):
    subprocess.run(["git", "-C", str(ROOT), "add", "-A", "queue", "posted"], check=True)
    if subprocess.run(["git", "-C", str(ROOT), "diff", "--cached", "--quiet"]).returncode:
        subprocess.run(["git", "-C", str(ROOT), "commit", "-qm", msg], check=True)
        for _ in range(3):
            if subprocess.run(["git", "-C", str(ROOT), "pull", "-q", "--rebase"]).returncode == 0 and \
               subprocess.run(["git", "-C", str(ROOT), "push", "-q"]).returncode == 0:
                return
            time.sleep(5)
        raise Fail("could not push the posted record")


def main():
    if not (TOKEN and IG):
        sys.exit("IG_TOKEN / IG_ID secrets missing")
    now = dt.datetime.now(dt.timezone.utc)
    items = sorted((json.loads(p.read_text()) for p in (ROOT / "queue").glob("*.json")),
                   key=lambda it: dt.datetime.fromisoformat(it["at"]))
    failed, tmp = [], ROOT / ".media"
    tmp.mkdir(exist_ok=True)
    for it in items:
        when = dt.datetime.fromisoformat(it["at"])
        if when > now:
            continue
        if now - when > dt.timedelta(hours=LATE_HOURS):
            print(f"HELD (more than {LATE_HOURS} h late, needs a new time): {it['at']} {it['id']}")
            continue
        print(f"due: {it['at']} {it['kind']} {it['id']}", flush=True)
        try:
            info = post_item(it, tmp)
        except (Fail, OSError) as e:
            print(f"  failed: {e}", flush=True)
            failed.append(it["id"])
            continue
        print(f"  posted: {info.get('permalink')}", flush=True)
        (ROOT / "queue" / f"{it['id']}.json").unlink()
        save(ROOT / "posted" / f"{it['id']}.json", {**it, "posted": info})
        commit(f"posted {it['id']}")
        for a in it["media"]:
            try:
                gh("release", "delete-asset", "queue", a, "-R", REPO, "-y")
            except Fail as e:
                print(f"  note: {e}")
    if failed:
        sys.exit(f"failed this run (tried again in 5 min while under {LATE_HOURS} h late): {', '.join(failed)}")


if __name__ == "__main__":
    main()
