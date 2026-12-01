"""
Gunicorn configuration for Catalyst LegalAI.

IMPORTANT: run a SINGLE worker with threads. The app keeps the upload-job
tracker in process memory, holds a per-process ChromaDB client, and caches BM25
indices at module level — none of which are shared across workers. Multiple
workers would mean a progress-poll could hit a worker that never saw the job.
Threads give us plenty of concurrency because the workload is I/O-bound
(waiting on the Gemini API). Scale vertically (bigger box / more threads); go
multi-worker only after moving state to Qdrant + Postgres + a shared job store.
"""
import os

bind = os.getenv("GUNICORN_BIND", "127.0.0.1:8000")
workers = 1
worker_class = "gthread"
threads = int(os.getenv("GUNICORN_THREADS", "8"))

# Document analysis + streaming chat are slow; don't let gunicorn kill them.
timeout = int(os.getenv("GUNICORN_TIMEOUT", "300"))
graceful_timeout = 30
keepalive = 5

accesslog = "-"
errorlog = "-"
loglevel = os.getenv("GUNICORN_LOGLEVEL", "info")
proc_name = "catalyst-legalai"
