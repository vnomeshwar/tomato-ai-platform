"""Run as a separate process: python -m trace_worker.main."""
import os
import time
from dotenv import load_dotenv
from .store import TraceStore


def main():
    load_dotenv()
    store=TraceStore(os.getenv("TOMATO_DB_PATH","data/tomato.sqlite3"))
    print("Tomato trace worker started",flush=True)
    try:
        while True:
            if not store.drain(100):
                time.sleep(.2)
    except KeyboardInterrupt:
        print("Trace worker stopped")


if __name__=="__main__":
    main()
