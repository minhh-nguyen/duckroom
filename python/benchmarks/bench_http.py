"""Count what DuckDB reads over HTTP: a local server that serves the files by byte range."""

# pyright: reportUnusedCallResult=false

import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar, override

from benchmarks.bench_common import HTTP_QUERIES, Raw, Run, open_connection, put_m
from benchmarks.bench_dataset import Bench


class Counter(BaseHTTPRequestHandler):
    """Serve byte ranges of the files, and count what is sent."""

    protocol_version: str = "HTTP/1.1"
    files: ClassVar[dict[str, bytes]] = {}
    lock: threading.Lock = threading.Lock()
    gets: int = 0
    sent: int = 0

    def respond(self, body: bool) -> None:
        data = self.files[self.path.strip("/")]
        match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        start, end = 0, len(data)
        if match:
            start = int(match[1])
            end = min(int(match[2]) + 1, end) if match[2] else end
        if body:
            with Counter.lock:
                Counter.gets += 1
                Counter.sent += end - start
        self.send_response(206 if match else 200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start))
        if match:
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{len(data)}")
        self.end_headers()
        if body:
            self.wfile.write(memoryview(data)[start:end])

    def do_GET(self) -> None:
        self.respond(True)

    def do_HEAD(self) -> None:
        self.respond(False)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


def http_tasks(
    bench: Bench,
    layout: str,
    urls: list[str],
    batches: list[list[int]],
    flat: list[int],
) -> list[tuple[str, int, Run]]:
    """The queries to count for one layout: (name, repeat number, action)."""
    actions = bench.actions(layout, urls, batches, flat)
    tasks: list[tuple[str, int, Run]] = [
        (name, 0, actions[name]) for name in HTTP_QUERIES
    ]
    if layout == "index":
        # An index reads local files only, so HTTP fetch would count zero bytes.
        return tasks

    def read(ids: list[int]) -> Run:
        return lambda connection: bench.fetch(connection, layout, urls, ids)

    return [
        *tasks,
        ("class_subset_32", 0, actions["class_subset_32"]),
        ("fetch_100_ids", 0, actions["fetch_100_ids"]),
        *(("fetch_1_image", n, read([i])) for n, i in enumerate(flat[:20])),
        *(
            ("fetch_batch_of_32", n, read(batch))
            for n, batch in enumerate(batches[:20])
        ),
        # One connection for the whole epoch: DuckDB may reuse what it read.
        ("random_epoch_read", 0, actions["random_epoch_read"]),
    ]


def measure_http(
    bench: Bench, files: dict[str, list[str]], batches: list[list[int]], threads: int
) -> Raw:
    """Run each task once per layout and record the MB and the GET requests it caused."""
    Counter.files = {
        f"{name}-{n}.parquet": Path(file).read_bytes()
        for name, paths in files.items()
        for n, file in enumerate(paths)
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), Counter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    raw: Raw = []
    flat = [i for batch in batches for i in batch]
    for layout in bench.layouts:
        urls = [
            f"http://127.0.0.1:{server.server_port}/{layout}-{n}.parquet"
            for n in range(len(files[layout]))
        ]
        for name, rep, action in http_tasks(bench, layout, urls, batches, flat):
            con = open_connection(threads)
            Counter.gets = Counter.sent = 0
            action(con)
            con.close()
            put_m(
                raw, name, threads, layout, rep, Counter.sent / 1e6, "http_bytes", "MB"
            )
            put_m(raw, name, threads, layout, rep, Counter.gets, "http_requests", "GET")
    server.shutdown()
    return raw
