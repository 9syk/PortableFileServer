import tempfile, threading
from core import defaults, generate

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        for n in (10**9, 2**32 + 1):
            print(
                generate(
                    dict(defaults(), dest=d, number=n, mode="ゼロ埋め"),
                    threading.Event(),
                    lambda *_: None,
                    True,
                )
            )
