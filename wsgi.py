"""
WSGI entry point for production servers (gunicorn / uwsgi).

Run with:
    gunicorn -c gunicorn.conf.py wsgi:app
"""
from app import create_app

app = create_app()
