import argparse
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m router", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("eval", help="score tool vs baseline on fixtures/, write results/")
    s = sub.add_parser("serve", help="start the comparison UI")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--no-open", action="store_true")
    d = sub.add_parser("demo", help="run eval, then start the UI")
    d.add_argument("--port", type=int, default=8765)
    d.add_argument("--no-open", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "eval":
        from .evaluate import main as ev
        ev()
    elif a.cmd == "serve":
        from .server import serve
        serve(a.host, a.port, open_browser=not a.no_open)
    elif a.cmd == "demo":
        from .evaluate import main as ev
        ev()
        from .server import serve
        serve("127.0.0.1", a.port, open_browser=not a.no_open)


if __name__ == "__main__":
    sys.exit(main())
