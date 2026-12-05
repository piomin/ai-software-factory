"""Parallel, resumable downloader for the weights of one Hugging Face repo.

Every LFS file is split into CHUNK_MB ranges that are fetched by STREAMS threads at once. A range that stalls or
runs slowly is retried from where it stopped. Finished ranges are recorded next to the file, so a restart resumes.
The result lands in the layout of the Hugging Face cache (blobs/<sha256>); snapshot_download then only fetches the
small files and creates the snapshot links.
"""
import os
import sys
import time
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
from huggingface_hub import HfApi, snapshot_download

REPO = os.environ.get("REPO", "RedHatAI/Qwen3.8-Flash-Next-NVFP4")
STREAMS = int(os.environ.get("STREAMS", "64"))
CHUNK = int(os.environ.get("CHUNK_MB", "256")) * 1024 * 1024
MIN_RATE = int(os.environ.get("MIN_STREAM_KBPS", "512")) * 1024
TOKEN = os.environ.get("HUGGING_FACE_HUB_TOKEN")
HF_HOME = os.environ.get("HF_HOME", "/cache/hf")
BLOBS = f"{HF_HOME}/hub/models--{REPO.replace('/', '--')}/blobs"
os.makedirs(BLOBS, exist_ok=True)


def log(msg):
    print(f"{time.strftime('%H:%M:%S', time.gmtime())} {msg}", flush=True)


class SlowStream(Exception):
    """A stream below MIN_STREAM_KBPS: dropped and retried silently, a slow stream is expected."""


class Counter:
    def __init__(self, start=0):
        self.value = start
        self.lock = threading.Lock()

    def add(self, n):
        with self.lock:
            self.value += n


class FileJob:
    def __init__(self, name, size, sha):
        self.name, self.size, self.sha = name, size, sha
        self.final = f"{BLOBS}/{sha}"
        self.dl = f"{BLOBS}/{sha}.dl"
        self.donef = f"{BLOBS}/{sha}.done"
        self.nchunks = (size + CHUNK - 1) // CHUNK
        self.done = set()
        self.lock = threading.Lock()
        self.fd = None

    def complete(self):
        return os.path.exists(self.final) and os.path.getsize(self.final) == self.size

    def prepare(self):
        self.fd = os.open(self.dl, os.O_RDWR | os.O_CREAT)
        os.ftruncate(self.fd, self.size)
        if os.path.exists(self.donef):
            with open(self.donef) as f:
                self.done = {int(x) for x in f.read().split() if x.strip().isdigit()}

    def chunk_range(self, idx):
        start = idx * CHUNK
        return start, min(start + CHUNK, self.size) - 1

    def mark(self, idx):
        with self.lock:
            self.done.add(idx)
            with open(self.donef, "a") as f:
                f.write(f"{idx}\n")


client = httpx.Client(
    limits=httpx.Limits(max_connections=STREAMS + 8, max_keepalive_connections=STREAMS),
    timeout=httpx.Timeout(connect=10, read=15, write=15, pool=120),
)
counter = Counter()


def fetch_chunk(job, idx):
    start, end = job.chunk_range(idx)
    url = f"https://huggingface.co/{REPO}/resolve/main/{job.name}"
    headers_base = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}
    pos, attempt = start, 0
    while pos <= end:
        attempt += 1
        t0, got = time.time(), 0
        try:
            with client.stream("GET", url, headers={**headers_base, "Range": f"bytes={pos}-{end}"},
                               follow_redirects=True) as r:
                if r.status_code != 206:
                    raise RuntimeError(f"HTTP {r.status_code}")
                for data in r.iter_bytes(1 << 20):
                    if pos + len(data) > end + 1:
                        data = data[: end + 1 - pos]
                    os.pwrite(job.fd, data, pos)
                    pos += len(data)
                    got += len(data)
                    counter.add(len(data))
                    el = time.time() - t0
                    if el > 20 and got / el < MIN_RATE:
                        raise SlowStream()
                    if pos > end:
                        break
        except Exception as e:  # retry this range from where it stopped
            if not isinstance(e, SlowStream) and attempt % 5 == 1:
                log(f"retry {job.name[-22:]} chunk {idx} attempt {attempt}: {type(e).__name__} {str(e)[:80]}")
            time.sleep(min(1 + attempt * 0.5, 8))
    job.mark(idx)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(8 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def main():
    info = HfApi(token=TOKEN).model_info(REPO, files_metadata=True)
    jobs = []
    for s in info.siblings:
        lfs = s.lfs
        if not lfs:
            continue
        sha = lfs.sha256 if hasattr(lfs, "sha256") else lfs["sha256"]
        size = lfs.size if hasattr(lfs, "size") else lfs["size"]
        jobs.append(FileJob(s.rfilename, size, sha))
    total = sum(j.size for j in jobs)
    log(f"{REPO}: {len(jobs)} LFS files, {total / 1e9:.1f} GB, {STREAMS} streams, {CHUNK >> 20} MB chunks")

    for name in os.listdir(BLOBS):  # partial files of the library downloader are of no use here
        if name.endswith(".incomplete"):
            os.remove(f"{BLOBS}/{name}")

    todo = []
    for j in jobs:
        if j.complete():
            counter.add(j.size)
            continue
        j.prepare()
        for idx in sorted(j.done):
            s, e = j.chunk_range(idx)
            counter.add(e - s + 1)
        todo += [(j, i) for i in range(j.nchunks) if i not in j.done]
    log(f"resuming with {counter.value / 1e9:.1f} GB present, {len(todo)} ranges to fetch")

    stop = threading.Event()

    def report():
        last, t = counter.value, time.time()
        while not stop.wait(30):
            now, v = time.time(), counter.value
            log(f"cache={v >> 20} MB {100 * v / total:.1f}% rate={(v - last) / (now - t) / 1048576:.0f} MB/s")
            last, t = v, now

    threading.Thread(target=report, daemon=True).start()
    with ThreadPoolExecutor(STREAMS) as pool:
        list(pool.map(lambda x: fetch_chunk(*x), todo))
    stop.set()
    log("all ranges fetched, verifying checksums")

    pending = [j for j in jobs if not j.complete()]
    with ThreadPoolExecutor(4) as pool:
        digests = list(pool.map(lambda j: sha256_of(j.dl), pending))
    for j, d in zip(pending, digests):
        if d != j.sha:
            log(f"CHECKSUM MISMATCH {j.name}: {d} != {j.sha}, discarding it")
            os.remove(j.dl)
            os.remove(j.donef)
            sys.exit(1)
        os.replace(j.dl, j.final)
        os.remove(j.donef)
        os.close(j.fd)
    log("checksums ok, linking the snapshot")

    n = 0
    while True:
        n += 1
        try:
            p = snapshot_download(REPO, max_workers=4)
            log(f"DONE {p}")
            return
        except Exception as e:
            log(f"snapshot attempt {n} failed: {type(e).__name__}: {str(e)[:200]}")
            time.sleep(5)


main()
