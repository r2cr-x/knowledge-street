#!/usr/bin/env python3
"""
Roz ek video:

  topic  ->  web research (NotebookLM)
         ->  Hindi material document banao  (material.md)
         ->  wahi material NotebookLM me source ke roop me upload karo
         ->  SIRF us material se Hindi video banao
         ->  video.mp4 download

Facebook pe upload manually karna hai — script sirf video banata hai.

Env vars:
  NOTEBOOKLM_AUTH_JSON   ~/.notebooklm/storage_state.json ka content   (required)
  LANG_CODE              default "hi"
  VIDEO_STYLE            auto | classic | whiteboard | kawaii | anime |
                         watercolor | retro-print | heritage | paper-craft
  VIDEO_FORMAT           explainer | brief
  TOPIC_OVERRIDE         topics.txt ke bajaye ye topic chalao
  KEEP_TOPIC             "1" = topic ko topics.txt se mat hatao (testing ke liye)
"""

import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOPICS_FILE = ROOT / "topics.txt"
DONE_FILE = ROOT / "done.md"
MATERIAL_DIR = ROOT / "material"          # apna likha hua material yahan rakho
OUT_DIR = ROOT / "out"

LANG = os.environ.get("LANG_CODE", "hi")
VIDEO_STYLE = os.environ.get("VIDEO_STYLE", "auto")
VIDEO_FORMAT = os.environ.get("VIDEO_FORMAT", "explainer")
KEEP_TOPIC = os.environ.get("KEEP_TOPIC", "") == "1"

SOURCE_READY_TIMEOUT = 900     # 15 min
REPORT_TIMEOUT = 1200          # 20 min
VIDEO_TIMEOUT = 3000           # 50 min

MATERIAL_INSTRUCTIONS = (
    "Ye ek YouTube/Facebook explainer video ka material hai. Hindi me likho, "
    "simple bol-chaal ki bhasha. Structure: (1) ek line ka hook, "
    "(2) 3-4 chhote sections clear headings ke saath, "
    "(3) har section me thos facts aur numbers, "
    "(4) aakhir me ek takeaway line. "
    "Jargon mat use karo. Har paragraph chhota rakho."
)


# ---------------------------------------------------------------- helpers

def log(msg):
    print(f"[{datetime.datetime.now():%H:%M:%S}] {msg}", flush=True)


def parse_json(text):
    """CLI progress lines print karta hai, JSON usually aakhir me hota hai."""
    candidates = [text.strip()] + [l.strip() for l in reversed(text.strip().splitlines())]
    for cand in candidates:
        if cand.startswith("{"):
            try:
                return json.loads(cand)
            except json.JSONDecodeError:
                continue
    i, j = text.find("{"), text.rfind("}")
    if i != -1 and j > i:
        return json.loads(text[i:j + 1])
    raise ValueError(f"CLI output me JSON nahi mila:\n{text[:800]}")


def nlm(*args, timeout=1800, want_json=False, allow_fail=False):
    cmd = ["notebooklm", *args]
    log("+ " + " ".join(str(a)[:80] for a in cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.stdout.strip():
        print(proc.stdout[-4000:], flush=True)
    if proc.returncode != 0:
        print(proc.stderr[-4000:], file=sys.stderr, flush=True)
        if allow_fail:
            return None
        if proc.returncode == 2:
            raise RuntimeError(f"Timeout: {' '.join(args[:3])}")
        raise RuntimeError(f"notebooklm {' '.join(args[:3])} fail hua (exit {proc.returncode})")
    return parse_json(proc.stdout) if want_json else proc.stdout


def artifact_id(payload):
    for key in ("artifact_id", "task_id", "id"):
        if payload.get(key):
            return payload[key]
    raise ValueError(f"Response me artifact id nahi mila: {payload}")


def slugify(text):
    s = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip().lower()
    return re.sub(r"[\s-]+", "-", s)[:60]


# ---------------------------------------------------------------- steps

def check_auth():
    if not os.environ.get("NOTEBOOKLM_AUTH_JSON"):
        sys.exit("NOTEBOOKLM_AUTH_JSON secret missing hai.")
    if nlm("auth", "check", timeout=120, allow_fail=True) is None:
        sys.exit(
            "NotebookLM auth fail — Google session cookies expire ho gaye.\n"
            "Fix: PC pe `notebooklm login` chalao, phir naya\n"
            "~/.notebooklm/storage_state.json NOTEBOOKLM_AUTH_JSON secret me paste karo."
        )


def pick_topic():
    override = os.environ.get("TOPIC_OVERRIDE", "").strip()
    if override:
        return None, override
    if not TOPICS_FILE.exists():
        sys.exit("topics.txt nahi mili.")
    for idx, line in enumerate(TOPICS_FILE.read_text(encoding="utf-8").splitlines()):
        text = line.strip()
        if text and not text.startswith("#"):
            return idx, text
    sys.exit("topics.txt khali hai — naye topics daalo.")


def wait_for_sources(nb):
    deadline = time.time() + SOURCE_READY_TIMEOUT
    while time.time() < deadline:
        data = nlm("source", "list", "--notebook", nb, "--json", timeout=180, want_json=True)
        sources = data.get("sources", [])
        states = [str(s.get("status", "")).lower() for s in sources]
        log(f"sources: {len(sources)} -> {states}")
        if sources and all(s == "ready" for s in states):
            return sources
        if sources and all(s in ("ready", "error") for s in states):
            ready = [s for s in sources if str(s.get("status", "")).lower() == "ready"]
            if ready:
                log(f"kuch sources fail hue, {len(ready)} ready ke saath aage badh rahe hain")
                return ready
            raise RuntimeError("Saare sources fail ho gaye.")
        time.sleep(20)
    raise RuntimeError("Sources time pe ready nahi hue.")


def generate_and_download(nb, gen_args, dl_kind, dest, wait_timeout):
    payload = nlm(*gen_args, "--notebook", nb, "--json", "--retry", "3",
                  timeout=600, want_json=True)
    aid = artifact_id(payload)
    log(f"artifact {aid} start hua, max {wait_timeout}s wait")
    nlm("artifact", "wait", aid, "-n", nb, "--timeout", str(wait_timeout),
        timeout=wait_timeout + 120)
    nlm("download", dl_kind, str(dest), "-a", aid, "-n", nb, timeout=900)
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError(f"{dl_kind} download hua par file khali hai: {dest}")
    log(f"{dl_kind} saved: {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
    return aid


def get_material(nb, topic, material_path):
    """Apna likha material use karo, warna research se banao."""
    manual = MATERIAL_DIR / f"{slugify(topic)}.md"
    if manual.exists():
        log(f"apna material mila: {manual.name} — research skip")
        material_path.write_text(manual.read_text(encoding="utf-8"), encoding="utf-8")
        return

    log("web research shuru")
    nlm("source", "add-research", topic, "--mode", "fast", "--import-all",
        "--notebook", nb, timeout=900)
    found = wait_for_sources(nb)
    log(f"{len(found)} research sources ready")

    log("material document bana rahe hain")
    generate_and_download(
        nb,
        ["generate", "report", "--format", "blog-post", "--language", LANG,
         "--append", MATERIAL_INSTRUCTIONS],
        "report", material_path, REPORT_TIMEOUT,
    )


def upload_material(nb, material_path):
    """Material ko source banakar upload karo, taaki video sirf isi pe bane."""
    payload = nlm("source", "add", str(material_path), "--notebook", nb,
                  "--json", timeout=600, want_json=True)
    sid = payload.get("source_id") or payload.get("id")
    if not sid:
        raise ValueError(f"source id nahi mila: {payload}")
    log(f"material upload hua as source {sid}")
    nlm("source", "wait", sid, "-n", nb, "--timeout", "600", timeout=720)
    return sid


def rotate_topic(idx, topic):
    today = datetime.date.today().isoformat()
    if idx is not None and not KEEP_TOPIC:
        lines = TOPICS_FILE.read_text(encoding="utf-8").splitlines()
        del lines[idx]
        TOPICS_FILE.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    header = "" if DONE_FILE.exists() else "# Ban chuke videos\n\n"
    with DONE_FILE.open("a", encoding="utf-8") as fh:
        fh.write(f"{header}- {today} — {topic}\n")
    left = sum(
        1 for l in TOPICS_FILE.read_text(encoding="utf-8").splitlines()
        if l.strip() and not l.strip().startswith("#")
    ) if TOPICS_FILE.exists() else 0
    log(f"topics.txt me {left} topics bache hain")
    if left <= 3:
        log("WARNING: topics khatam hone wale hain — aur daalo.")


# ---------------------------------------------------------------- main

def main():
    OUT_DIR.mkdir(exist_ok=True)
    check_auth()

    idx, topic = pick_topic()
    today = datetime.date.today().isoformat()
    log(f"TOPIC: {topic}")

    nb = nlm("create", f"{today} — {topic}", "--json", timeout=180, want_json=True)["id"]
    log(f"notebook {nb}")

    # 1 + 2. material banao (ya apna use karo)
    material = OUT_DIR / "material.md"
    get_material(nb, topic, material)

    # 3. material ko source ke roop me upload karo
    material_sid = upload_material(nb, material)

    # 4. SIRF us material se video banao
    video = OUT_DIR / f"{slugify(topic)}.mp4"
    generate_and_download(
        nb,
        ["generate", "video",
         f"Is material ke aadhar par Hindi me {topic} par short explainer video banao. "
         f"Simple bhasha, clear structure, aakhir me ek takeaway.",
         "-s", material_sid,
         "--format", VIDEO_FORMAT, "--style", VIDEO_STYLE, "--language", LANG],
        "video", video, VIDEO_TIMEOUT,
    )

    rotate_topic(idx, topic)
    log(f"ho gaya — video: out/{video.name}")


if __name__ == "__main__":
    main()
